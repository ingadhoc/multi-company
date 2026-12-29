from odoo import api, fields, models


class ProductTemplate(models.Model):
    """
    Espejo a nivel template de la lógica de product.product: parado en una
    branch, expone el costo (standard_price) de la compañía raíz del grupo
    cuando la categoría está marcada como 'shared_to_branches'.

    El form de producto (y el de variante, que lo hereda) muestra el costo del
    template; por eso los campos auxiliares se replican acá para que la vista
    pueda hacer el swap de solo lectura sin tocar standard_price ni la valoración.
    """

    _inherit = "product.template"

    is_cost_shared_from_parent = fields.Boolean(
        compute="_compute_is_cost_shared_from_parent",
        help="True cuando la compañía activa es una branch y la categoría del "
        "producto está compartida a branches: el costo debe leerse de la "
        "compañía raíz del grupo, no de la branch.",
    )
    parent_standard_price = fields.Float(
        string="Cost (Parent Company)",
        compute="_compute_parent_standard_price",
        digits="Product Price",
        groups="base.group_user",
        help="Costo de solo lectura que se muestra en las branches para "
        "productos cuya categoría está compartida a branches. El valor se "
        "toma de la compañía raíz del grupo, de modo que todo el grupo "
        "muestre un único costo unificado.",
    )

    @api.depends_context("company")
    @api.depends("categ_id.shared_to_branches")
    def _compute_is_cost_shared_from_parent(self):
        company = self.env.company
        is_branch = bool(company.parent_id)
        # shared_to_branches es company_dependent y se edita en la raíz del grupo:
        # lo leemos siempre en ese contexto para no depender del valor sincronizado
        # en la branch.
        root_company = company.root_id
        for template in self:
            template.is_cost_shared_from_parent = (
                is_branch and template.categ_id._get_shared_valuation(root_company) != "none"
            )

    @api.depends_context("company")
    @api.depends("company_id", "categ_id.shared_to_branches")
    def _compute_cost_method(self):
        """The core takes the method of the product's company: for a product of a branch, the
        root would see the branch's standard cost and never compute the group's cost."""
        super()._compute_cost_method()
        root = self.env.company
        if root.parent_id:
            return
        for template in self.filtered("company_id"):
            categ = template.categ_id
            if template.company_id.sudo().root_id == root and categ._get_shared_valuation(root) == "group_cost":
                template.cost_method = categ.sudo().with_company(root).property_cost_method or root.sudo().cost_method

    def write(self, vals):
        res = super().write(vals)
        if "categ_id" in vals:
            self.product_variant_ids.with_company(self.env.company.root_id)._recompute_group_cost()
        return res

    @api.depends_context("company")
    @api.depends("standard_price", "categ_id.shared_to_branches")
    def _compute_parent_standard_price(self):
        root_company = self.env.company.root_id
        for template in self:
            if template.is_cost_shared_from_parent:
                template.parent_standard_price = template.sudo().with_company(root_company).standard_price
            else:
                template.parent_standard_price = template.standard_price
