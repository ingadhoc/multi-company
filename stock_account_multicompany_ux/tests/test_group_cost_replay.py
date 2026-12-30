from datetime import timedelta

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestGroupCostReplay(TransactionCase):
    """The core's AVCO replay cases (stock_account TestStockValuationAVCO), run on a
    'Unified cost' product. With every move on the parent they must give the core's
    numbers; with moves spread over the group, the same numbers for the whole group."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.env["res.company"].create({"name": "Parent Co RPL"})
        cls.branch = cls.env["res.company"].create({"name": "Branch Co RPL", "parent_id": cls.parent.id})
        cls.env.user.company_ids = [Command.link(cls.parent.id), Command.link(cls.branch.id)]
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.parent.id, cls.branch.id]))
        cls.warehouse = {
            company: cls.env["stock.warehouse"].search([("company_id", "=", company.id)])
            for company in (cls.parent, cls.branch)
        }
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.categ = (
            cls.env["product.category"]
            .with_company(cls.parent)
            .create(
                {
                    "name": "Group cost RPL",
                    "property_cost_method": "average",
                    "property_valuation": "periodic",
                    "shared_to_branches": "group_cost",
                }
            )
        )
        cls.product = (
            cls.env["product.product"]
            .with_company(cls.parent)
            .create({"name": "Product RPL", "is_storable": True, "categ_id": cls.categ.id})
        )

    def _done(self, company, vals):
        move = (
            self.env["stock.move"]
            .with_company(company)
            .create({"product_id": self.product.id, "uom_id": self.product.uom_id.id, **vals})
        )
        move._action_confirm()
        move._action_assign()
        move.quantity = vals["product_uom_qty"]
        move.picked = True
        move._action_done()
        return move

    def _in(self, company, quantity, unit_cost):
        return self._done(
            company,
            {
                "location_id": self.supplier_location.id,
                "location_dest_id": self.warehouse[company].lot_stock_id.id,
                "product_uom_qty": quantity,
                "price_unit": unit_cost,
                "value_manual": unit_cost * quantity,
            },
        )

    def _out(self, company, quantity):
        return self._done(
            company,
            {
                "location_id": self.warehouse[company].lot_stock_id.id,
                "location_dest_id": self.customer_location.id,
                "product_uom_qty": quantity,
            },
        )

    def _set_quantity(self, move, quantity):
        # Same as the core helper: retroactively change a done move.
        price_unit = move._get_price_unit()
        move.quantity = quantity
        move.value_manual = price_unit * quantity

    def _cost(self, company=None):
        return self.product.with_company(company or self.parent).standard_price

    def _group_value(self):
        self.env.invalidate_all()
        return sum(
            self.product.with_company(company).with_context(allowed_company_ids=company.ids).total_value
            for company in (self.parent, self.branch)
        )

    def _group_qty(self):
        return sum(
            self.product.with_company(company).with_context(allowed_company_ids=company.ids).qty_available
            for company in (self.parent, self.branch)
        )

    # Every move on the parent: the core's own numbers.

    def test_parent_only_increase_in_quantity(self):
        move1 = self._in(self.parent, 10, 10)
        self._in(self.parent, 10, 20)
        self._out(self.parent, 15)
        self._set_quantity(move1, 15)
        self.assertEqual((self._group_value(), self._group_qty(), self._cost()), (140, 10, 14))

    def test_parent_only_decrease_in_quantity(self):
        move1 = self._in(self.parent, 10, 10)
        self._in(self.parent, 10, 20)
        self._out(self.parent, 15)
        self._set_quantity(move1, 5)
        self.assertEqual((self._group_value(), self._group_qty()), (0, 0))

    def test_parent_only_increase_out_quantity(self):
        self._in(self.parent, 10, 10)
        self._in(self.parent, 10, 20)
        out = self._out(self.parent, 15)
        self._set_quantity(out, 20)
        self.assertEqual((self._group_value(), self._group_qty(), self._cost()), (0, 0, 15))

    def test_parent_only_decrease_out_quantity(self):
        self._in(self.parent, 10, 10)
        self._in(self.parent, 10, 20)
        out = self._out(self.parent, 15)
        self._set_quantity(out, 10)
        self.assertEqual((self._group_value(), self._group_qty(), self._cost()), (150, 10, 15))

    def test_parent_only_backdated_receipt(self):
        now = fields.Datetime.now()
        self._in(self.parent, 10, 10)
        out = self._out(self.parent, 8)
        in2 = self._in(self.parent, 10, 20)
        self.assertEqual((out.value, self._group_value()), (-80, 220))
        in2.date = now - timedelta(days=15)
        self.assertEqual((out.value, self._group_value()), (-120, 180))

    def test_parent_only_corrected_receipt_value(self):
        receipt = self._in(self.parent, 10, 10)
        out = self._out(self.parent, 10)
        self.assertEqual(out.value, -100)
        receipt.value_manual = 150
        self.assertEqual((receipt.value, out.value, self._group_value()), (150, -150, 0))

    def test_parent_only_negative_stock(self):
        self._in(self.parent, 10, 10)
        self._in(self.parent, 10, 20)
        self._out(self.parent, 30)
        self._in(self.parent, 10, 30)
        self._in(self.parent, 10, 40)
        self.assertEqual((self._group_value(), self._group_qty()), (400, 10))

    # Moves spread over the group: the same numbers for the whole group.

    def test_group_corrected_parent_receipt_reprices_branch_sale(self):
        receipt = self._in(self.parent, 10, 10)
        self._in(self.branch, 10, 20)
        sale = self._out(self.branch, 10)
        self.assertEqual(sale.value, -150)
        receipt.value_manual = 300
        # (300 + 200) / 20 = 25: the branch sale took 10 units at 25.
        self.assertEqual((self._cost(), self._cost(self.branch)), (25, 25))
        self.assertEqual((sale.value, self._group_value()), (-250, 250))

    def test_group_backdated_branch_receipt_reprices_parent_sale(self):
        now = fields.Datetime.now()
        self._in(self.parent, 10, 10)
        sale = self._out(self.parent, 8)
        branch_receipt = self._in(self.branch, 10, 20)
        self.assertEqual((sale.value, self._group_value()), (-80, 220))
        branch_receipt.date = now - timedelta(days=15)
        self.assertEqual((sale.value, self._group_value()), (-120, 180))

    def test_group_decrease_branch_sale_quantity(self):
        self._in(self.parent, 10, 10)
        self._in(self.branch, 10, 20)
        sale = self._out(self.branch, 10)
        self._set_quantity(sale, 5)
        self.assertEqual((self._group_value(), self._group_qty(), self._cost(self.branch)), (225, 15, 15))
