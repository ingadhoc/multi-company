from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestBranchSharedScope(TransactionCase):
    """Who can share the cost, what a branch cannot change, and the legal entity suggestion."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.env["res.company"].create({"name": "Parent Co 132117", "vat": "VAT-PARENT"})
        cls.branch = cls.env["res.company"].create({"name": "Branch Co 132117", "parent_id": cls.parent.id})
        cls.env.user.company_ids = [Command.link(cls.parent.id), Command.link(cls.branch.id)]
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.parent.id, cls.branch.id]))
        cls.Category = cls.env["product.category"].with_company(cls.parent)

    def _shared_category(self):
        return self.Category.create(
            {"name": "Shared 132117", "property_cost_method": "average", "shared_to_branches": "group_cost"}
        )

    def test_not_shared_without_a_stored_value(self):
        """A company that never set the option reads 'Not shared'."""
        categ = self.Category.create({"name": "Fallback 132117"})
        other = self.env["res.company"].create({"name": "Other Co 132117"})

        self.assertEqual(categ.with_company(other).shared_to_branches, "none")
        self.assertIn(categ, self.Category.with_company(other).search([("shared_to_branches", "=", "none")]))

    def test_needs_branches(self):
        standalone = self.env["res.company"].create({"name": "Standalone Co 132117"})
        categ = self.Category.create({"name": "Standalone 132117"})
        with self.assertRaisesRegex(UserError, "Standalone Co 132117"):
            categ.with_company(standalone).shared_to_branches = "group_cost"

    def test_mixed_tree_shares_the_cost(self):
        """Branches with and without a warehouse take the same cost, and a warehouse can come or go."""
        only_invoices = self.env["res.company"].create({"name": "Branch B 132117", "parent_id": self.parent.id})
        warehouse = self.env["stock.warehouse"].search([("company_id", "=", only_invoices.id)])
        warehouse.active = False

        categ = self._shared_category()

        for branch in self.branch + only_invoices:
            self.assertEqual(categ.with_company(branch).shared_to_branches, "group_cost")
        warehouse.active = True
        warehouse.action_archive()
        self.assertFalse(warehouse.active)

    def test_propagates_to_branches_not_selected(self):
        """Configured with only the parent in the company switcher, it still reaches every branch."""
        env = self.env(context=dict(self.env.context, allowed_company_ids=[self.parent.id]))
        categ = env["product.category"].create({"name": "Parent only 132117", "property_cost_method": "average"})

        categ.shared_to_branches = "group_cost"

        branch_categ = categ.with_company(self.branch)
        self.assertEqual(branch_categ.shared_to_branches, "group_cost")
        self.assertEqual(branch_categ.property_cost_method, "standard")

    def test_branch_cannot_change_shared_valuation(self):
        categ = self._shared_category()
        branch_categ = categ.with_company(self.branch)
        self.assertTrue(branch_categ.is_valuation_shared_from_parent)
        with self.assertRaisesRegex(UserError, "Parent Co 132117"):
            branch_categ.property_cost_method = "average"

        # Once the parent stops sharing it, the branch configures it on its own.
        categ.shared_to_branches = "none"
        branch_categ.property_cost_method = "fifo"
        self.assertEqual(categ.with_company(self.parent).property_cost_method, "average")

    def test_branch_cannot_change_shared_cost(self):
        categ = self._shared_category()
        product = (
            self.env["product.product"]
            .with_company(self.parent)
            .create({"name": "Product 132117", "is_storable": True, "categ_id": categ.id, "standard_price": 100.0})
        )
        branch_product = product.with_company(self.branch)
        with self.assertRaisesRegex(UserError, "Product 132117"):
            branch_product.standard_price = 80.0
        # Writing the cost it already has is let through, as creating a product does.
        branch_product.standard_price = branch_product.standard_price

        product.standard_price = 120.0
        self.assertEqual(branch_product.standard_price, 120.0)

    def test_cogs_on_delivering_company_suggested_from_the_tax_id(self):
        Company = self.env["res.company"]
        same = Company.create({"name": "Same VAT", "parent_id": self.parent.id, "vat": "VAT-PARENT"})
        other = Company.create({"name": "Other VAT", "parent_id": self.parent.id, "vat": "VAT-OTHER"})

        self.assertFalse(self.parent.cogs_on_delivering_company)
        self.assertTrue(self.branch.cogs_on_delivering_company, "No tax ID of its own")
        self.assertTrue(same.cogs_on_delivering_company)
        self.assertFalse(other.cogs_on_delivering_company)

        # A later change of the tax ID does not move the valuation on its own...
        self.branch.vat = "VAT-OTHER"
        self.assertTrue(self.branch.cogs_on_delivering_company)
        # ... but the form suggests the new value.
        with Form(same) as form:
            form.vat = "VAT-OTHER"
            self.assertFalse(form.cogs_on_delivering_company)
