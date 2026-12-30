from odoo import api, fields, models
from odoo.exceptions import UserError

SHARED_VALUATION_SELECTION = [
    ("none", "Not shared"),
    ("group_cost", "Unified cost"),
]

# Category fields the root company imposes on its branches, by shared valuation.
SHARED_VALUATION_FIELDS = {
    "group_cost": {
        "shared_to_branches",
        "property_cost_method",
        # stock_currency_valuation, when it is installed
        "valuation_currency_id",
    },
}


class ProductCategory(models.Model):
    """
    Shares the inventory costing of a parent company with its branches, through
    'shared_to_branches':

    - none: every company values its stock on its own, as in standard Odoo.
    - group_cost: one cost for the whole group, computed on the root with the
      purchases of every company. The branches are valued at standard cost with it;
      the valuation (periodic or perpetual) is copied from the root and can be changed
      on each branch, and the accounts are their own.
    """

    _inherit = "product.category"

    is_branch_company = fields.Boolean(
        compute="_compute_is_branch_company",
        help="True when the active company is a branch (has a parent company).",
    )

    company_has_branches = fields.Boolean(
        compute="_compute_is_branch_company",
        help="True when the active company has branches (child companies). "
        "shared_to_branches solo tiene sentido cuando la compañía realmente "
        "tiene branches, por eso el campo se oculta en compañías standalone.",
    )

    shared_to_branches = fields.Selection(
        selection=SHARED_VALUATION_SELECTION,
        string="Shared Stock Valuation to Branches",
        company_dependent=True,
        default="none",
        help=(
            "Not shared: the parent and each branch value their stock on their own. A branch "
            "that sells from another company's warehouse takes the cost of that delivery.\n\n"
            "Unified cost: one cost for the whole group. An average or FIFO cost on the parent counts "
            "the purchases and the quantities of every company, and transfers inside the group "
            "do not change it. The branches are valued at that cost, whether they have a warehouse "
            "or not. They take the parent's inventory valuation (periodic or perpetual), which can "
            "be changed on each branch.\n\n"
            "This field is company-dependent: it is edited on the group's root "
            "company and synced down to its branches, so each company group can "
            "decide independently which categories are shared."
        ),
    )

    parent_shared_valuation = fields.Selection(
        selection=SHARED_VALUATION_SELECTION,
        compute="_compute_is_valuation_shared_from_parent",
        help="Shared valuation the root company sets for this category, seen from a branch.",
    )

    is_valuation_shared_from_parent = fields.Boolean(
        compute="_compute_is_valuation_shared_from_parent",
        help="True when the active company is a branch and the root company shares "
        "this category's valuation: the branch cannot change it.",
    )

    @api.depends_context("company")
    def _compute_is_valuation_shared_from_parent(self):
        company = self.env.company
        if not company.parent_id:
            self.is_valuation_shared_from_parent = False
            self.parent_shared_valuation = "none"
            return
        for categ in self:
            categ.parent_shared_valuation = categ._get_shared_valuation()
            categ.is_valuation_shared_from_parent = categ.parent_shared_valuation != "none"

    def _get_shared_valuation(self, company=None):
        """Shared valuation the root company of ``company`` (the active one by default) sets."""
        if not self:
            return "none"
        self.ensure_one()
        root = (company or self.env.company).root_id
        return self.sudo().with_company(root).shared_to_branches or "none"

    def write(self, vals):
        if not self.env.context.get("shared_valuation_sync"):
            self._check_branch_valuation_change(vals.keys())
            if vals.get("shared_to_branches", "none") != "none":
                self._check_share_to_branches(vals["shared_to_branches"])
        res = super().write(vals)
        # Si se modificaron campos de valoración o el flag 'shared_to_branches',
        # propagar la configuración a las branches para mantener coherencia.
        propagate_fields = {"shared_to_branches", "property_cost_method", "property_valuation", "valuation_currency_id"}
        if propagate_fields & vals.keys():
            self._propagate_valuation_to_branches(
                copy_valuation=bool({"shared_to_branches", "property_valuation"} & vals.keys())
            )
        # The core only recomputes the cost when the costing method changes.
        if vals.get("shared_to_branches") == "group_cost" and not self.env.context.get("shared_valuation_sync"):
            self.env["product.product"].with_context(active_test=False).search(
                [("categ_id", "in", self.ids)]
            )._recompute_group_cost()
        return res

    @api.model_create_multi
    def create(self, vals_list):
        if isinstance(vals_list, dict):
            vals_list = [vals_list]
        for shared in {vals.get("shared_to_branches", "none") for vals in vals_list} - {"none"}:
            self._check_share_to_branches(shared)
        categs = super().create(vals_list)
        # Si la categoría se crea con shared_to_branches desde el inicio,
        # propagar la configuración de valoración a las branches inmediatamente.
        for categ, vals in zip(categs, vals_list):
            if vals.get("shared_to_branches", "none") != "none":
                categ._propagate_valuation_to_branches(copy_valuation=True)
        return categs

    def _propagate_valuation_to_branches(self, branches=None, copy_valuation=False):
        """
        Sincroniza desde la compañía raíz (padre) hacia todas sus branches:

        - shared_to_branches: siempre (también al pasar a none). Como es un
          campo company_dependent, la raíz es la fuente de verdad y las branches
          quedan en espejo; así cualquier lectura del flag en contexto de branch
          (stock_move, account_move_line, etc.) es coherente con la raíz.
        - group_cost: la branch queda en costo estándar, sea cual sea el método
          de la raíz, y toma el costo del grupo. Las cuentas siguen siendo las de
          cada branch. La valuación se copia solo con ``copy_valuation``, para no
          pisar la que se haya cambiado en una branch.
        - none: la branch gestiona su propia configuración.

        Solo propaga si el método se ejecuta en contexto de la compañía RAÍZ.
        Si se llama desde una branch (parent_id existe), se ignora para evitar
        propagaciones inversas o circulares.
        """
        root_company = self.env.company

        # Guardia: solo propagar desde la compañía raíz, nunca desde una branch.
        if root_company.parent_id:
            return

        # Every branch of the group, not only the ones selected in the company switcher:
        # _sync_shared_cost_to_branches copies the root's cost to all of them.
        if branches is None:
            branches = root_company._get_cost_group() - root_company
        if not branches:
            return

        for categ in self:
            root_categ = categ.with_company(root_company)
            shared = root_categ.shared_to_branches or "none"

            values = {"shared_to_branches": shared}
            if shared == "group_cost":
                values["property_cost_method"] = "standard"
                if copy_valuation:
                    values["property_valuation"] = root_categ.property_valuation or root_company.inventory_valuation
                if "valuation_currency_id" in categ._fields:
                    values["valuation_currency_id"] = root_categ.valuation_currency_id.id

            for branch in branches:
                categ.sudo().with_company(branch).with_context(shared_valuation_sync=True).write(values)

            if shared == "group_cost":
                self.env["product.product"].with_context(active_test=False).search(
                    [("categ_id", "=", categ.id)]
                )._sync_shared_cost_to_branches()

    def _check_branch_valuation_change(self, fnames):
        """A branch cannot change what the root imposes on a category it shares."""
        company = self.env.company
        if not company.parent_id:
            return
        shared = self.filtered(lambda c: SHARED_VALUATION_FIELDS.get(c._get_shared_valuation(), set()) & fnames)
        if shared:
            raise UserError(
                self.env._(
                    "The inventory valuation of %(categories)s is shared to branches by %(root)s. "
                    "Change it on %(root)s, or set 'Shared Stock Valuation to Branches' to "
                    "'Not shared' there to configure each branch on its own.",
                    categories=", ".join(shared.mapped("display_name")),
                    root=company.root_id.name,
                )
            )

    @api.model
    def _check_share_to_branches(self, shared):
        """The unified cost is shared by a parent company that has branches."""
        company = self.env.company
        if shared == "group_cost" and not company.parent_id and not company.child_ids:
            raise UserError(self.env._("%(company)s has no branches to share its cost with.", company=company.name))

    @api.depends_context("company")
    def _compute_is_branch_company(self):
        """
        Calcula dos flags sobre la compañía activa (dependen del contexto de
        compañía para recalcularse al cambiar de empresa):

        - is_branch_company: la compañía activa es una branch (tiene parent_id).
        - company_has_branches: la compañía activa tiene branches (child_ids).

        Se usan en la vista para mostrar shared_to_branches únicamente en
        compañías padre que efectivamente tienen branches (no en branches ni en
        compañías standalone sin hijos).
        """
        company = self.env.company
        is_branch = bool(company.parent_id)
        has_branches = bool(company.child_ids)
        for categ in self:
            categ.is_branch_company = is_branch
            categ.company_has_branches = has_branches
