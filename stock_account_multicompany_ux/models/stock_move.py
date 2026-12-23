from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def _get_cogs_price_unit(self, quantity=0):
        """Value the branch's COGS as Odoo does, but from the parent company.

        With "Stock on the parent" the branch's own cost is empty: average and FIFO take
        the value of the delivery, and standard takes the parent's cost.

        :param quantity: quantity in the product's UoM
        :return: COGS unit price in the company currency
        """
        # Company of the invoice, sent by _get_cogs_value: it may not be the one of the moves.
        branch_company = self.env["res.company"].browse(self.env.context.get("branch_company"))
        parent_company = branch_company.parent_id
        # The category is company dependent and the parent is the one that sets it.
        if (
            len(self.product_id) != 1
            or not parent_company
            or self.product_id.categ_id._get_shared_valuation(parent_company) != "parent_stock"
        ):
            return super()._get_cogs_price_unit(quantity)
        # sudo: a branch user may not have access to the parent.
        return super(StockMove, self.sudo().with_company(parent_company))._get_cogs_price_unit(quantity)
