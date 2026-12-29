from collections import defaultdict

from odoo import api, fields, models
from odoo.tools import SQL


class ResCompany(models.Model):
    _inherit = "res.company"

    cogs_on_delivering_company = fields.Boolean(
        string="Count Cost of Goods Sold on the Company that Delivers",
        compute="_compute_cogs_on_delivering_company",
        store=True,
        readonly=False,
        help="If this branch invoices goods that another company of the group delivered, the "
        "inventory closing counts that cost on the company that delivered. In the same way, a "
        "vendor bill counts on the company that received the goods.\n"
        "Use it when the branch is the same business as its parent company, for example one that "
        "only invoices. Leave it unchecked if it has its own tax ID: the cost stays on the "
        "company that invoices.",
    )

    # Only suggested from the tax ID when the branch is created or edited in the form: a later
    # change of the tax ID must not move the inventory valuation on its own.
    @api.depends("parent_id")
    def _compute_cogs_on_delivering_company(self):
        for company in self:
            company.cogs_on_delivering_company = company._suggest_cogs_on_delivering_company(company.partner_id.vat)

    @api.onchange("vat")
    def _onchange_vat_cogs_on_delivering_company(self):
        self.cogs_on_delivering_company = self._suggest_cogs_on_delivering_company(self.vat)

    @api.onchange("cogs_on_delivering_company")
    def _onchange_cogs_on_delivering_company(self):
        """The count covers every past invoice, also the ones of closed periods."""
        company = self._origin
        if not company or company.cogs_on_delivering_company == self.cogs_on_delivering_company:
            return None
        if (
            not self.env["account.move"]
            .sudo()
            .search_count(
                [("company_id", "=", company.id), ("state", "=", "posted"), ("move_type", "!=", "entry")], limit=1
            )
        ):
            return None
        return {
            "warning": {
                "title": self.env._("Warning"),
                "message": self.env._("This change also adjusts the previous invoices in the next closing."),
            }
        }

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        for root, branches in companies.filtered("parent_id").grouped("root_id").items():
            categories = self.env["product.category"].sudo().with_company(root)
            categories.search([("shared_to_branches", "=", "group_cost")])._propagate_valuation_to_branches(
                branches=branches, copy_valuation=True
            )
        return companies

    def _suggest_cogs_on_delivering_company(self, vat):
        self.ensure_one()
        if not self.parent_id:
            return False
        return not vat or vat == self.sudo().parent_id.root_id.vat

    def _get_cost_group(self):
        """The root company of ``self`` and all its branches."""
        self.ensure_one()
        return self.env["res.company"].sudo().search([("id", "child_of", self.root_id.id)])

    def _get_cogs_on_delivering_companies(self):
        """The root and its marked branches: what one invoices counts on the one that moved the goods."""
        self.ensure_one()
        return self._get_cost_group().filtered(lambda c: not c.parent_id or c.cogs_on_delivering_company)

    def get_inventory_accounting_value(self, at_date=None):
        """Count what a company invoices on the company that moved the goods.

        A branch that invoices what another company delivered, or is billed for what another
        one received, books on the stock valuation account units it never had: it would show
        an adjustment on both companies.
        """
        res = super().get_inventory_accounting_value(at_date=at_date)
        # The query below does not apply the access rules.
        if not self.env.su and self not in self.env.user.company_ids:
            return res
        companies = self._get_cogs_on_delivering_companies()
        if len(companies) < 2 or self not in companies:
            return res
        values = defaultdict(float, res)
        for invoicing_id, moving_id, account_id, balance in self._get_balance_moved_by_others(companies, at_date):
            account = self.env["account.account"].browse(account_id)
            if moving_id == self.id:
                values[account] += balance
            elif invoicing_id == self.id:
                values[account] -= balance
        return {account: value for account, value in values.items() if not self.currency_id.is_zero(value)}

    def _get_balance_moved_by_others(self, companies, at_date=None):
        """Balance of the stock valuation account booked by the invoices and bills of one of
        ``companies`` for what another one delivered or received.

        Taken order line by order line. A line moved by several companies is split by the
        value each one moved.

        :return: [(invoicing company id, moving company id, account id, balance)]
        """
        accounts = self.env["account.account"]
        for company in companies:
            categories = self.env["product.category"].sudo().with_company(company)
            accounts |= company.account_stock_valuation_id
            accounts |= categories.search(
                [("property_stock_valuation_account_id", "!=", False)]
            ).property_stock_valuation_account_id
        if not accounts:
            return []
        aml_fnames = ["account_id", "balance", "cogs_origin_id", "company_id", "date", "display_type", "parent_state"]
        move_fnames = ["company_id", "is_in", "is_out", "sale_line_id", "state", "value"]
        moved = SQL(
            """
            SELECT rel.invoice_line_id AS origin_id, sm.company_id, sm.value
              FROM sale_order_line_invoice_rel rel
              JOIN stock_move sm ON sm.sale_line_id = rel.order_line_id
             WHERE sm.state = 'done'
               AND sm.is_out
               AND rel.invoice_line_id IN (SELECT origin_id FROM booked)
            """
        )
        # purchase_stock is not a dependency.
        if "purchase_line_id" in self.env["stock.move"]._fields:
            aml_fnames.append("purchase_line_id")
            move_fnames.append("purchase_line_id")
            moved = SQL(
                """
                %s
                UNION ALL
                SELECT bill_line.id AS origin_id, sm.company_id, sm.value
                  FROM account_move_line bill_line
                  JOIN stock_move sm ON sm.purchase_line_id = bill_line.purchase_line_id
                 WHERE sm.state = 'done'
                   AND sm.is_in
                   AND bill_line.id IN (SELECT origin_id FROM booked)
                """,
                moved,
            )
        self.env["account.move.line"].flush_model([*aml_fnames, "sale_line_ids"])
        self.env["stock.move"].flush_model(move_fnames)
        # The bill's own line books the valuation account; an invoice does it with its cogs
        # lines, as a bill does with its price difference.
        return self.env.execute_query(
            SQL(
                """
                WITH booked AS (
                    SELECT company_id, account_id, balance, COALESCE(cogs_origin_id, id) AS origin_id
                      FROM account_move_line
                     WHERE (display_type = 'product' OR (display_type = 'cogs' AND cogs_origin_id IS NOT NULL))
                       AND parent_state = 'posted'
                       AND company_id = ANY(%(companies)s)
                       AND account_id = ANY(%(accounts)s)
                       %(date_filter)s
                ), moved AS (
                    SELECT origin_id,
                           company_id,
                           SUM(value) AS value,
                           SUM(SUM(value)) OVER (PARTITION BY origin_id) AS total
                      FROM (%(moved)s) AS moves
                  GROUP BY origin_id, company_id
                )
                SELECT booked.company_id,
                       moved.company_id,
                       booked.account_id,
                       SUM(booked.balance * moved.value / moved.total)
                  FROM booked
                  JOIN moved ON moved.origin_id = booked.origin_id
                 WHERE moved.total != 0
                   AND moved.company_id != booked.company_id
                   AND moved.company_id = ANY(%(companies)s)
              GROUP BY booked.company_id, moved.company_id, booked.account_id
                """,
                companies=companies.ids,
                accounts=accounts.ids,
                date_filter=SQL("AND date <= %s", at_date) if at_date else SQL(),
                moved=moved,
            )
        )
