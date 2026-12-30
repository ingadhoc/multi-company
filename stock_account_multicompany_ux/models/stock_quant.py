from odoo import api, models


class StockQuant(models.Model):
    _inherit = "stock.quant"

    def _get_quants_of_other_companies(self):
        """Quants the *All Branches* privilege lets the user read in companies they cannot access."""
        if self.env.su:
            return self.browse()
        return self.filtered(lambda quant: quant.company_id and quant.company_id not in self.env.user.company_ids)

    # The native computes switch to the quant's company, which raises for a company the
    # user cannot access: those quants are computed as superuser.
    @api.depends_context("company")
    @api.depends("product_categ_id.property_cost_method")
    def _compute_cost_method(self):
        others = self._get_quants_of_other_companies()
        super(StockQuant, self - others)._compute_cost_method()
        if others:
            super(StockQuant, others.sudo())._compute_cost_method()

    @api.depends("company_id", "location_id", "owner_id", "product_id", "quantity")
    def _compute_value(self):
        others = self._get_quants_of_other_companies()
        super(StockQuant, self - others)._compute_value()
        if others:
            super(StockQuant, others.sudo())._compute_value()
