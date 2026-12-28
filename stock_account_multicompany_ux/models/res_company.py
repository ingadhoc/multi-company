from collections import defaultdict

from odoo import api, fields, models
from odoo.tools import SQL


class ResCompany(models.Model):
    _inherit = "res.company"

    is_same_legal_entity = fields.Boolean(
        string="Same Legal Entity as the Parent",
        compute="_compute_is_same_legal_entity",
        store=True,
        readonly=False,
        help="The branch and its parent company are the same legal entity. When one of them "
        "invoices what another one delivered, the inventory valuation counts that cost of goods "
        "sold on the company that delivered.\n"
        "Leave it unchecked for a branch with its own tax ID: the cost stays on the company that "
        "invoices, as a debt between the companies.",
    )

    # Only suggested from the tax ID when the branch is created or edited in the form: a later
    # change of the tax ID must not move the inventory valuation on its own.
    @api.depends("parent_id")
    def _compute_is_same_legal_entity(self):
        for company in self:
            company.is_same_legal_entity = company._suggest_same_legal_entity(company.partner_id.vat)

    @api.onchange("vat")
    def _onchange_vat_same_legal_entity(self):
        self.is_same_legal_entity = self._suggest_same_legal_entity(self.vat)

    def _suggest_same_legal_entity(self, vat):
        self.ensure_one()
        if not self.parent_id:
            return False
        return not vat or vat == self.sudo().parent_id.root_id.vat

    def _get_cost_group(self):
        """The root company of ``self`` and all its branches."""
        self.ensure_one()
        return self.env["res.company"].sudo().search([("id", "child_of", self.root_id.id)])

    def _get_same_legal_entity_companies(self):
        """The companies of the group that are one legal entity: the root and its marked branches."""
        self.ensure_one()
        return self._get_cost_group().filtered(lambda c: not c.parent_id or c.is_same_legal_entity)

    def get_inventory_accounting_value(self, at_date=None):
        """Count the cost of goods sold on the company that delivered.

        A branch that invoices what another company delivered credits the stock valuation
        account with units it never had: it would show an adjustment on both companies.
        """
        res = super().get_inventory_accounting_value(at_date=at_date)
        entity = self._get_same_legal_entity_companies()
        if len(entity) < 2 or self not in entity:
            return res
        values = defaultdict(float, res)
        for invoicing_id, delivering_id, account_id, balance in self._get_cogs_delivered_by_others(entity, at_date):
            account = self.env["account.account"].browse(account_id)
            if delivering_id == self.id:
                values[account] += balance
            elif invoicing_id == self.id:
                values[account] -= balance
        return {account: value for account, value in values.items() if not self.currency_id.is_zero(value)}

    def _get_cogs_delivered_by_others(self, entity, at_date=None):
        """Balance of the stock valuation account booked by the invoices of a company of ``entity``
        for what another one delivered.

        Taken sale by sale. A line delivered from several companies is split by the value each
        one delivered.

        :return: [(invoicing company id, delivering company id, account id, balance)]
        """
        accounts = self.env["account.account"]
        for company in entity:
            categories = self.env["product.category"].sudo().with_company(company)
            accounts |= company.account_stock_valuation_id
            accounts |= categories.search(
                [("property_stock_valuation_account_id", "!=", False)]
            ).property_stock_valuation_account_id
        if not accounts:
            return []
        self.env["account.move.line"].flush_model(
            ["account_id", "balance", "cogs_origin_id", "company_id", "date", "display_type", "parent_state"]
        )
        self.env["account.move.line"].flush_model(["sale_line_ids"])
        self.env["stock.move"].flush_model(["company_id", "is_out", "sale_line_id", "state", "value"])
        return self.env.execute_query(
            SQL(
                """
                WITH cogs AS (
                    SELECT id, company_id, account_id, balance, cogs_origin_id
                      FROM account_move_line
                     WHERE display_type = 'cogs'
                       AND parent_state = 'posted'
                       AND company_id = ANY(%(companies)s)
                       AND account_id = ANY(%(accounts)s)
                       AND cogs_origin_id IS NOT NULL
                       %(date_filter)s
                ), delivered AS (
                    SELECT rel.invoice_line_id AS origin_id,
                           sm.company_id,
                           SUM(sm.value) AS value,
                           SUM(SUM(sm.value)) OVER (PARTITION BY rel.invoice_line_id) AS total
                      FROM sale_order_line_invoice_rel rel
                      JOIN stock_move sm ON sm.sale_line_id = rel.order_line_id
                     WHERE sm.state = 'done'
                       AND sm.is_out
                       AND rel.invoice_line_id IN (SELECT cogs_origin_id FROM cogs)
                  GROUP BY rel.invoice_line_id, sm.company_id
                )
                SELECT cogs.company_id,
                       delivered.company_id,
                       cogs.account_id,
                       SUM(cogs.balance * delivered.value / delivered.total)
                  FROM cogs
                  JOIN delivered ON delivered.origin_id = cogs.cogs_origin_id
                 WHERE delivered.total != 0
                   AND delivered.company_id != cogs.company_id
                   AND delivered.company_id = ANY(%(companies)s)
              GROUP BY cogs.company_id, delivered.company_id, cogs.account_id
                """,
                companies=entity.ids,
                accounts=accounts.ids,
                date_filter=SQL("AND date <= %s", at_date) if at_date else SQL(),
            )
        )
