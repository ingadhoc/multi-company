from odoo import api, models


class ProductValue(models.Model):
    _inherit = "product.value"

    @api.model_create_multi
    def create(self, vals_list):
        """A cost set on the root is kept on the root, where the group's cost is computed: the
        core keeps it on the product's company, which may be a branch."""
        root = self.env.company
        if not root.parent_id and root.child_ids:
            for vals in vals_list:
                if vals.get("move_id") or vals.get("lot_id") or vals.get("company_id", root.id) == root.id:
                    continue
                product = self.env["product.product"].browse(vals.get("product_id"))
                company = self.env["res.company"].sudo().browse(vals["company_id"])
                if company.root_id == root and product.with_company(root)._get_group_cost_products():
                    vals["company_id"] = root.id
        return super().create(vals_list)
