from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _use_inventory_valuation(self):
        # Same reason as in _get_cogs_value: some modules (repair) already read the deliveries
        # here, and without sudo the empty result stays in cache for the cost.
        if self.company_id.parent_id:
            self = self.sudo()  # noqa: PLW0642
        return super(AccountMoveLine, self)._use_inventory_valuation()

    def _get_cogs_value(self):
        # sudo: the delivery may belong to a company of the group the user cannot access. The
        # core would not see it and would book no cost of goods sold.
        if self.company_id.parent_id:
            self = self.sudo()  # noqa: PLW0642
        return super(AccountMoveLine, self)._get_cogs_value()
