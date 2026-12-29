from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _sudo_for_group_deliveries(self):
        """``self`` as superuser, only when another company of the group delivered the line and
        the user cannot access that delivery: the core would not see it and would book no cost
        of goods sold. In any other case the user's own access applies.
        """
        self.ensure_one()
        if self.env.su or not self.company_id.parent_id or not self.ids:
            return self
        deliveries = (
            self.env["stock.move"]
            .sudo()
            .search([("sale_line_id.invoice_lines", "in", self.ids), ("state", "=", "done")])
        )
        hidden = deliveries - deliveries.sudo(False)._filtered_access("read").sudo()
        if not hidden or hidden.company_id - self.company_id._get_cost_group():
            return self
        self.check_access("read")
        return self.sudo()

    def _invalidate_deliveries(self):
        """The deliveries in cache depend on who read them first."""
        self.invalidate_recordset(["cogs_move_ids", "sale_line_ids"])
        self.env["sale.order.line"].invalidate_model(["move_ids"])

    def _use_inventory_valuation(self):
        line = self._sudo_for_group_deliveries()
        if line.env.su == self.env.su:
            return super()._use_inventory_valuation()
        self._invalidate_deliveries()
        res = super(AccountMoveLine, line)._use_inventory_valuation()
        self._invalidate_deliveries()
        return res

    def _get_cogs_value(self):
        line = self._sudo_for_group_deliveries()
        if line.env.su == self.env.su:
            return super()._get_cogs_value()
        self._invalidate_deliveries()
        res = super(AccountMoveLine, line)._get_cogs_value()
        self._invalidate_deliveries()
        return res
