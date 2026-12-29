from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

# Costs a branch copies from the root. The second one comes from
# stock_currency_valuation, when it is installed.
SHARED_COST_FIELDS = {"standard_price", "standard_price_in_currency"}


class ProductProduct(models.Model):
    """
    Extiende product.product para mostrar, parado en una branch, el costo
    (standard_price) definido en la compañía raíz del grupo cuando la categoría
    del producto está marcada como 'shared_to_branches'.

    standard_price es un campo company_dependent: cada compañía guarda su propio
    valor. En una branch ese valor suele estar vacío/0, porque el costo del grupo
    se define en el padre. Para que el usuario vea el costo correcto sin alterar
    el storage ni la valoración contable, se expone un campo computado de solo
    lectura ('parent_standard_price') que la vista muestra en lugar de
    standard_price cuando corresponde.
    """

    _inherit = "product.product"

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
        for product in self:
            product.is_cost_shared_from_parent = (
                is_branch and product.categ_id._get_shared_valuation(root_company) != "none"
            )

    @api.depends_context("company")
    @api.depends("standard_price", "categ_id.shared_to_branches")
    def _compute_parent_standard_price(self):
        root_company = self.env.company.root_id
        for product in self:
            if product.is_cost_shared_from_parent:
                product.parent_standard_price = product.sudo().with_company(root_company).standard_price
            else:
                product.parent_standard_price = product.standard_price

    @api.model_create_multi
    def create(self, vals_list):
        products = super().create(vals_list)
        # Created from a branch, a product still takes the root's cost.
        products.with_company(self.env.company.root_id)._sync_shared_cost_to_branches()
        return products

    def write(self, vals):
        # Odoo's own cost updates (average cost, FIFO) pass disable_auto_revaluation.
        if "standard_price" in vals and not self.env.context.get("disable_auto_revaluation"):
            self._check_branch_cost_change(vals["standard_price"])
        res = super().write(vals)
        if SHARED_COST_FIELDS & vals.keys():
            self._sync_shared_cost_to_branches()
        return res

    def _check_branch_cost_change(self, new_cost):
        """A branch cannot change the cost of a product whose category the root shares.

        Writing the same cost is let through: creating a product writes its cost.
        """
        company = self.env.company
        if not company.parent_id:
            return
        digits = self.env["decimal.precision"].precision_get("Product Price")
        shared = self.filtered(
            lambda p: p.categ_id._get_shared_valuation() != "none"
            and float_compare(p.standard_price, new_cost or 0.0, precision_digits=digits)
        )
        if shared:
            raise UserError(
                self.env._(
                    "The cost of %(products)s is shared to branches by %(root)s. Change it on %(root)s, "
                    "or set 'Shared Stock Valuation to Branches' to 'Not shared' on its category to "
                    "manage each branch's cost on its own.",
                    products=", ".join(shared[:5].mapped("display_name")),
                    root=company.root_id.name,
                )
            )

    # -------------------------------------------------------------------------
    # Unified cost (group_cost)
    # -------------------------------------------------------------------------

    def _get_group_cost_products(self):
        """Products whose cost is one for the whole group of the active company.

        Lot valuation keeps a cost per lot, so it is left out.
        """
        root = self.env.company.root_id
        return self.filtered(lambda p: not p.lot_valuated and p.categ_id._get_shared_valuation(root) == "group_cost")

    def _get_group_average_products(self):
        """group_cost products with average cost, on the root company: their average sees the group."""
        company = self.env.company
        if company.parent_id or not company.child_ids:
            return self.browse()
        return self._get_group_cost_products().filtered(lambda p: p.cost_method == "average")

    def _get_shared_costs(self):
        """The costs a branch copies from the root, as {field: value}."""
        self.ensure_one()
        return {fname: self[fname] for fname in SHARED_COST_FIELDS if fname in self._fields}

    def _sync_shared_cost_to_branches(self):
        """Set the root company's current cost on every branch, for group_cost products.

        Only the current cost is written, with no product.value: in 20.0 a product.value
        revalues the branch's moves. The branch reads its cost history from the root
        (see _run_standard).
        """
        company = self.env.company
        if company.parent_id or not company.child_ids:
            return
        products = self._get_group_cost_products()
        if not products:
            return
        branches = company._get_cost_group() - company
        for product in products:
            costs = product.sudo().with_company(company)._get_shared_costs()
            for branch in branches:
                branch_product = product.sudo().with_company(branch)
                if branch_product._get_shared_costs() != costs:
                    branch_product.with_context(shared_valuation_sync=True, disable_auto_revaluation=True).write(costs)

    def _recompute_group_cost(self):
        """Compute the group's cost with the stock of every company, and copy it to the branches."""
        self._get_group_average_products().sudo()._update_standard_price()
        self._sync_shared_cost_to_branches()

    def _update_standard_price(self, extra_value=None, extra_quantity=None):
        group_products = self._get_group_cost_products()
        if group_products and self.env.company.parent_id:
            # A branch's receipt moves the group's cost: recompute it on the root.
            group_products.sudo().with_company(self.env.company.root_id)._update_standard_price()
            if extra_value is not None or extra_quantity is not None:
                extra_value = {p: v for p, v in (extra_value or {}).items() if p not in group_products}
                extra_quantity = {p: q for p, q in (extra_quantity or {}).items() if p not in group_products}
            return super(ProductProduct, self - group_products)._update_standard_price(
                extra_value=extra_value, extra_quantity=extra_quantity
            )
        # The incremental update only knows the root's quantity: recompute them in full.
        group_products = self._get_group_average_products()
        if group_products and extra_value is not None and extra_quantity is not None:
            extra_value = {p: v for p, v in extra_value.items() if p not in group_products}
            extra_quantity = {p: q for p, q in extra_quantity.items() if p not in group_products}
        return super()._update_standard_price(extra_value=extra_value, extra_quantity=extra_quantity)

    def _run_avco(self, at_date=None, lot=None, force_recompute=None, correction=False):
        """On the root, the average of group_cost products is the core's, over the group's moves.

        The context makes stock.move._search and the opening quantity see every company of
        the group, and leaves out the transfers inside it. The value returned is the root's
        own stock at that cost.
        """
        group_products = self._get_group_average_products()
        if (
            lot
            or not group_products
            or self.env.context.get("group_cost_company_ids")
            or (not at_date and not force_recompute and not correction)
        ):
            return super()._run_avco(at_date=at_date, lot=lot, force_recompute=force_recompute, correction=correction)
        others = self - group_products
        prices, values = {}, {}
        if others:
            prices, values = super(ProductProduct, others)._run_avco(
                at_date=at_date, lot=lot, force_recompute=force_recompute, correction=correction
            )
        group = self.env.company._get_cost_group()
        group_prices, _group_values = super(
            ProductProduct, group_products.with_context(group_cost_company_ids=group.ids)
        )._run_avco(at_date=at_date, force_recompute=force_recompute, correction=correction)
        own = group_products.with_context(to_date=at_date) if at_date else group_products
        own_qty = {p.id: p.qty_available for p in own._with_valuation_context()}
        group_values = {pid: price * own_qty.get(pid, 0.0) for pid, price in group_prices.items()}
        return {**prices, **group_prices}, {**values, **group_values}

    def _run_standard(self, at_date=None, lot=None, correction=False):
        """On a branch, group_cost products take the group's cost at the date from the root.

        No cost history is kept on the branch, and its moves are not replayed: they were
        valued at the group's cost when they were done.
        """
        company = self.env.company
        group_products = self._get_group_cost_products() if company.parent_id and not lot else self.browse()
        if not group_products or not (at_date or correction):
            return super()._run_standard(at_date=at_date, lot=lot, correction=correction)
        others = self - group_products
        prices, values = {}, {}
        if others:
            prices, values = super(ProductProduct, others)._run_standard(
                at_date=at_date, lot=lot, correction=correction
            )
        if correction:
            group_prices = {p.id: p.standard_price for p in group_products}
        else:
            group_prices = group_products.sudo().with_company(company.root_id)._get_group_cost_at(at_date)
        group_values = {p.id: group_prices.get(p.id, p.standard_price) * p.qty_available for p in group_products}
        return {**prices, **group_prices}, {**values, **group_values}

    def _get_group_cost_at(self, at_date):
        """The group's cost at ``at_date``, computed on the root: {product_id: cost}."""
        prices = {}
        for cost_method, products in self.grouped("cost_method").items():
            if cost_method == "average":
                prices.update(products._run_avco(at_date=at_date)[0])
            elif cost_method == "fifo":
                prices.update(products._run_fifo(at_date=at_date)[0])
            else:
                prices.update(products._run_standard(at_date=at_date)[0])
        return prices

    def _get_domain_locations(self):
        # The group's average counts the stock of every company of the group.
        group_ids = self.env.context.get("group_cost_company_ids")
        ctx = self.env.context
        if not group_ids or any(
            ctx.get(key) for key in ("location", "search_location", "warehouse_id", "search_warehouse")
        ):
            return super()._get_domain_locations()
        warehouses = self.env["stock.warehouse"].sudo().search([("company_id", "in", group_ids)])
        return self._get_domain_locations_new(set(warehouses.view_location_id.ids))
