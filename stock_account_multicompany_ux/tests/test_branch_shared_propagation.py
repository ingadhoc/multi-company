from odoo.tests import tagged

from .test_branch_parent_cost import TestBranchParentCostCommon


@tagged("post_install", "-at_install")
class TestBranchSharedScopePropagation(TestBranchParentCostCommon):
    def test_propagates_to_branches_not_selected(self):
        """Configured with only the parent selected in the company switcher, the
        category still reaches every branch, as the parent's cost does."""
        env = self.env(context=dict(self.env.context, allowed_company_ids=[self.parent.id]))
        categ = (
            env["product.category"]
            .with_company(self.parent)
            .create({"name": "Parent only PC132117", "property_cost_method": "average"})
        )
        categ.shared_to_branches = "parent_cost"
        branch_categ = categ.with_company(self.branch)
        self.assertEqual(branch_categ.shared_to_branches, "parent_cost")
        self.assertEqual(branch_categ.property_cost_method, "standard")
