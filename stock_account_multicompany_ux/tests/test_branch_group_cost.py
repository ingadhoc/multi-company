import itertools
from datetime import timedelta

from freezegun import freeze_time
from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestBranchGroupCost(TransactionCase):
    """'Unified cost': every branch has its own stock and its own
    valuation, valued at standard cost with one cost for the whole group."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.env["res.company"].create({"name": "Parent Co PC132117"})
        cls.branch = cls.env["res.company"].create({"name": "Branch Co PC132117", "parent_id": cls.parent.id})
        cls.env.user.company_ids = [Command.link(cls.parent.id), Command.link(cls.branch.id)]
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.parent.id, cls.branch.id]))
        # In tests Odoo creates a warehouse for every new company.
        cls.parent_warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.parent.id)])
        cls.branch_warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.branch.id)])
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.transit_location = cls.env.ref("stock.stock_location_inter_company")
        cls.categ = (
            cls.env["product.category"]
            .with_company(cls.parent)
            .create(
                {
                    "name": "Group cost PC132117",
                    "property_cost_method": "average",
                    "property_valuation": "periodic",
                    "shared_to_branches": "group_cost",
                }
            )
        )
        cls.product = (
            cls.env["product.product"]
            .with_company(cls.parent)
            .create({"name": "Product PC132117", "is_storable": True, "categ_id": cls.categ.id})
        )

    def _receive(self, company, warehouse, quantity, unit_cost):
        return self._receive_many(company, warehouse, [(self.product, quantity, unit_cost)])

    def _receive_many(self, company, warehouse, lines):
        """Receive [(product, quantity, unit cost)] in one batch, as a receipt does."""
        moves = (
            self.env["stock.move"]
            .with_company(company)
            .create(
                [
                    {
                        "product_id": product.id,
                        "location_id": self.supplier_location.id,
                        "location_dest_id": warehouse.lot_stock_id.id,
                        "uom_id": product.uom_id.id,
                        "product_uom_qty": quantity,
                        "picking_type_id": warehouse.in_type_id.id,
                        "price_unit": unit_cost,
                        "value_manual": unit_cost * quantity,
                    }
                    for product, quantity, unit_cost in lines
                ]
            )
        )
        moves._action_confirm()
        moves._action_assign()
        moves.picked = True
        moves._action_done()
        return moves

    def _costs(self):
        return (
            self.product.with_company(self.parent).standard_price,
            self.product.with_company(self.branch).standard_price,
        )

    def test_branch_costing_is_standard_and_copies_the_valuation(self):
        branch_categ = self.categ.with_company(self.branch)
        self.assertEqual(branch_categ.shared_to_branches, "group_cost")
        self.assertEqual(branch_categ.property_cost_method, "standard")
        self.assertEqual(self.categ.with_company(self.parent).property_cost_method, "average")
        self.assertTrue(branch_categ.is_valuation_shared_from_parent)
        with self.assertRaisesRegex(UserError, "Parent Co PC132117"):
            branch_categ.property_cost_method = "average"
        # The valuation follows the parent's changes, and can be changed on the branch.
        self.assertEqual(branch_categ.property_valuation, "periodic")
        self.categ.with_company(self.parent).property_valuation = "real_time"
        self.assertEqual(branch_categ.property_valuation, "real_time")
        branch_categ.property_valuation = "periodic"

        # A change on the parent does not reach the branch's costing method.
        self.categ.with_company(self.parent).property_cost_method = "fifo"
        self.assertEqual(branch_categ.property_cost_method, "standard")
        self.assertEqual(branch_categ.property_valuation, "periodic", "Not reset by another change")

    def test_valuation_is_copied_when_the_cost_becomes_unified(self):
        categ = self.categ.with_company(self.parent)
        categ.shared_to_branches = "none"
        categ.property_valuation = "real_time"
        self.assertEqual(categ.with_company(self.branch).property_valuation, "periodic")
        categ.shared_to_branches = "group_cost"
        self.assertEqual(categ.with_company(self.branch).property_valuation, "real_time")

    def test_new_branch_takes_the_unified_cost(self):
        self.categ.with_company(self.parent).property_valuation = "real_time"
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        new = self.env["res.company"].create({"name": "New Branch PC132117", "parent_id": self.parent.id})
        categ = self.categ.with_company(new)
        self.assertEqual(
            (categ.shared_to_branches, categ.property_cost_method, categ.property_valuation),
            ("group_cost", "standard", "real_time"),
        )
        self.assertEqual(self.product.with_company(new).standard_price, 100.0)

    def _move(self, company, source, dest, quantity, unit_cost=None, **vals):
        move = (
            self.env["stock.move"]
            .with_company(company)
            .create(
                {
                    "product_id": self.product.id,
                    "location_id": source.id,
                    "location_dest_id": dest.id,
                    "uom_id": self.product.uom_id.id,
                    "product_uom_qty": quantity,
                    **({"price_unit": unit_cost, "value_manual": unit_cost * quantity} if unit_cost else {}),
                    **vals,
                }
            )
        )
        move._action_confirm()
        move._action_assign()
        move.picked = True
        move._action_done()
        return move

    def _new_move(self, company, source, dest, quantity, **vals):
        move = (
            self.env["stock.move"]
            .with_company(company)
            .create(
                {
                    "product_id": self.product.id,
                    "location_id": source.id,
                    "location_dest_id": dest.id,
                    "uom_id": self.product.uom_id.id,
                    "product_uom_qty": quantity,
                    **vals,
                }
            )
        )
        move._action_confirm()
        return move

    def _done(self, move):
        move._action_assign()
        move.picked = True
        move._action_done()
        return move

    def _send(self, from_company, from_warehouse, to_company, to_warehouse, quantity, **vals):
        """Send a transfer to another company of the group, through transit.

        As the resupply between companies does, both halves are chained from the start:
        returns the sending move, done, and the receiving one, waiting.
        """
        arrival = self._new_move(to_company, self.transit_location, to_warehouse.lot_stock_id, quantity)
        sent = self._new_move(
            from_company,
            from_warehouse.lot_stock_id,
            self.transit_location,
            quantity,
            move_dest_ids=[Command.link(arrival.id)],
            **vals,
        )
        return self._done(sent), arrival

    def test_branch_takes_the_parent_cost_without_history(self):
        self.product.with_company(self.parent).standard_price = 100.0
        self.assertEqual(self._costs(), (100.0, 100.0))
        branch_product = self.product.with_company(self.branch)
        self.assertTrue(branch_product.is_cost_shared_from_parent)
        with self.assertRaisesRegex(UserError, "Product PC132117"):
            branch_product.standard_price = 80.0
        # The branch reads its history from the parent: no copy is kept.
        self.assertFalse(
            self.env["product.value"].search(
                [("product_id", "=", self.product.id), ("company_id", "=", self.branch.id), ("move_id", "=", False)]
            )
        )

    def test_every_purchase_moves_the_cost(self):
        """Criterion 1: purchases of any company of the group set the cost."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        self._receive(self.branch, self.branch_warehouse, 10, 200.0)
        self.assertEqual(self._costs(), (150.0, 150.0))
        self.assertFalse(
            self.env["product.value"].search(
                [("product_id", "=", self.product.id), ("company_id", "=", self.branch.id), ("move_id", "=", False)]
            )
        )

    def test_parent_purchase_weighs_on_branch_units(self):
        """Criterion 2: (5 at 100 on the parent + 5 at 100 on the branch + 10 at 130) / 20."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        _sent, arrival = self._send(self.parent, self.parent_warehouse, self.branch, self.branch_warehouse, 5)
        self._done(arrival)
        self._receive(self.parent, self.parent_warehouse, 10, 130.0)
        self.assertEqual(self._costs(), (115.0, 115.0))

    def test_units_in_transit_still_count(self):
        """Criterion 3: a purchase while a transfer travels weighs on the units in transit."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        _sent, arrival = self._send(self.parent, self.parent_warehouse, self.branch, self.branch_warehouse, 5)
        self._receive(self.parent, self.parent_warehouse, 5, 160.0)
        self.assertEqual(self._costs(), (120.0, 120.0))
        self._done(arrival)
        self.assertEqual(self._costs(), (120.0, 120.0))

    def test_sale_between_companies_does_not_move_the_cost(self):
        """Criterion 4: a sale from the parent to the branch, bought at 150, keeps the cost."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        self._move(
            self.parent,
            self.parent_warehouse.lot_stock_id,
            self.customer_location,
            5,
            partner_id=self.branch.partner_id.id,
        )
        self._move(
            self.branch,
            self.supplier_location,
            self.branch_warehouse.lot_stock_id,
            5,
            150.0,
            partner_id=self.parent.partner_id.id,
        )
        self.assertEqual(self._costs(), (100.0, 100.0))

    def test_location_decides_with_a_contact_of_a_company(self):
        """Delivered to the customers location it is a sale; through transit, a transfer."""
        for contact_type, location, expected in (
            ("contact", self.customer_location, 130.0),
            ("delivery", self.customer_location, 130.0),
            ("contact", self.transit_location, 120.0),
            ("delivery", self.transit_location, 120.0),
        ):
            with self.subTest(contact_type=contact_type, location=location.name):
                self.product = self.product.copy()
                contact = self.env["res.partner"].create(
                    {"name": "Contact", "parent_id": self.branch.partner_id.id, "type": contact_type}
                )
                self._receive(self.parent, self.parent_warehouse, 10, 100.0)
                self._move(
                    self.parent,
                    self.parent_warehouse.lot_stock_id,
                    location,
                    5,
                    partner_id=contact.id,
                )
                self._receive(self.parent, self.parent_warehouse, 5, 160.0)
                self.assertEqual(self._costs(), (expected, expected))

    def test_manual_transfer_without_partner_does_not_move_the_cost(self):
        """Both halves loaded by hand through transit, not chained and with no partner."""

        def transfer(company, warehouse, source, dest, with_picking):
            vals = {}
            if with_picking:
                picking = (
                    self.env["stock.picking"]
                    .with_company(company)
                    .create(
                        {
                            "picking_type_id": warehouse.int_type_id.id,
                            "location_id": source.id,
                            "location_dest_id": dest.id,
                        }
                    )
                )
                self.assertFalse(picking.partner_id)
                vals["picking_id"] = picking.id
            self._move(company, source, dest, 5, **vals)

        parent_stock = self.parent_warehouse.lot_stock_id
        branch_stock = self.branch_warehouse.lot_stock_id
        for with_picking in (True, False):
            with self.subTest(with_picking=with_picking):
                self.product = self.product.copy()
                self._receive(self.parent, self.parent_warehouse, 10, 100.0)
                transfer(self.parent, self.parent_warehouse, parent_stock, self.transit_location, with_picking)
                self._receive(self.parent, self.parent_warehouse, 5, 160.0)
                self.assertEqual(self._costs(), (120.0, 120.0))
                transfer(self.branch, self.branch_warehouse, self.transit_location, branch_stock, with_picking)
                self.assertEqual(self._costs(), (120.0, 120.0))

    def test_returned_transfer_does_not_move_the_cost(self):
        """Criterion 5: sending back a transfer keeps the cost, also after a later purchase."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        _sent, arrival = self._send(self.parent, self.parent_warehouse, self.branch, self.branch_warehouse, 5)
        self._done(arrival)
        self._receive(self.parent, self.parent_warehouse, 5, 160.0)
        self.assertEqual(self._costs(), (120.0, 120.0))
        _back, back_arrival = self._send(
            self.branch,
            self.branch_warehouse,
            self.parent,
            self.parent_warehouse,
            5,
            origin_returned_move_id=arrival.id,
        )
        self._done(back_arrival)
        self.assertEqual(self._costs(), (120.0, 120.0))

    def test_sale_does_not_move_the_cost(self):
        """Criterion 6: a sale from any company goes out at the group's cost."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        self._receive(self.branch, self.branch_warehouse, 10, 200.0)
        sale = self._move(self.branch, self.branch_warehouse.lot_stock_id, self.customer_location, 4)
        self.assertEqual(sale.value, -600.0)
        self.assertEqual(self._costs(), (150.0, 150.0))

    def test_standard_cost_set_on_a_parent_without_warehouse(self):
        """A parent that only groups its branches sets the cost by hand: a branch's purchase, with
        periodic valuation, does not move it."""
        self.parent_warehouse.active = False
        self.categ.with_company(self.parent).property_cost_method = "standard"
        self.product.with_company(self.parent).standard_price = 100.0

        self._receive(self.branch, self.branch_warehouse, 10, 160)

        self.assertEqual(self._costs(), (100.0, 100.0))
        self.assertEqual(self.product.with_company(self.branch).total_value, 1000.0)

    def test_each_company_values_its_own_stock(self):
        """Criterion 8: the value of each company is its own stock at the group's cost, also at a date."""
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        self._receive(self.branch, self.branch_warehouse, 30, 200.0)
        now = fields.Datetime.now()
        for company, expected in ((self.parent, 1750.0), (self.branch, 5250.0)):
            product = self.product.with_company(company).with_context(allowed_company_ids=company.ids)
            self.assertAlmostEqual(product.total_value, expected)
            self.assertAlmostEqual(product.with_context(to_date=now).total_value, expected)

    def test_correcting_a_past_receipt_updates_the_cost(self):
        """The current cost follows a corrected receipt, and the branch's earlier sale is repriced."""
        receipt = self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        self._receive(self.branch, self.branch_warehouse, 10, 200.0)
        sale = self._move(self.branch, self.branch_warehouse.lot_stock_id, self.customer_location, 5)
        self.assertEqual(sale.value, -750.0)

        receipt.value_manual = 2000.0
        # (2000 + 2000) / 20, over the 15 units left.
        self.assertEqual(self._costs(), (200.0, 200.0))
        self.assertEqual(sale.value, -1000.0)

    def test_correcting_a_receipt_from_any_active_company(self):
        """The sale is repriced whoever bought, whoever sold and whatever company is active."""
        warehouses = {self.parent: self.parent_warehouse, self.branch: self.branch_warehouse}
        for buyer, seller, active in itertools.product(warehouses, repeat=3):
            with self.subTest(buyer=buyer.name, seller=seller.name, active=active.name):
                self.product = self.product.copy()
                receipt = self._receive(buyer, warehouses[buyer], 10, 150.0)
                if seller != buyer:
                    _sent, arrival = self._send(buyer, warehouses[buyer], seller, warehouses[seller], 5)
                    self._done(arrival)
                sale = self._move(seller, warehouses[seller].lot_stock_id, self.customer_location, 5)
                self.assertEqual(sale.value, -750.0)

                receipt.with_company(active).value_manual = 2000.0

                self.assertEqual(self._costs(), (200.0, 200.0))
                self.assertEqual(sale.value, -1000.0)

    def test_average_of_several_products_in_one_receipt(self):
        """Each product of a receipt keeps its own average over the group."""
        other = (
            self.env["product.product"]
            .with_company(self.parent)
            .create({"name": "Other PC132117", "is_storable": True, "categ_id": self.categ.id})
        )
        self._receive_many(self.parent, self.parent_warehouse, [(self.product, 10, 10.0), (other, 10, 30.0)])
        self._receive_many(self.branch, self.branch_warehouse, [(self.product, 10, 50.0), (other, 30, 50.0)])

        # (10 at 10 + 10 at 50) / 20 and (10 at 30 + 30 at 50) / 40.
        self.assertEqual(self._costs(), (30.0, 30.0))
        self.assertEqual(
            (other.with_company(self.parent).standard_price, other.with_company(self.branch).standard_price),
            (45.0, 45.0),
        )

    def test_parent_accounting_value_leaves_out_the_branches(self):
        """Each branch books its own stock: the parent does not add it to its value."""
        account = self.env["account.account"].create(
            {
                "code": "SVPC132",
                "name": "Stock Valuation PC132117",
                "account_type": "asset_current",
                "company_ids": [Command.link(self.parent.id)],
            }
        )
        counterpart = self.env["account.account"].create(
            {
                "code": "CPPC132",
                "name": "Counterpart PC132117",
                "account_type": "expense",
                "company_ids": [Command.link(self.parent.id)],
            }
        )
        journal = self.env["account.journal"].create(
            {"name": "Misc PC132117", "code": "MPC13", "type": "general", "company_id": self.parent.id}
        )
        entry = (
            self.env["account.move"]
            .with_company(self.branch)
            .create(
                {
                    "journal_id": journal.id,
                    "company_id": self.branch.id,
                    "line_ids": [
                        Command.create({"account_id": account.id, "product_id": self.product.id, "debit": 500.0}),
                        Command.create({"account_id": counterpart.id, "credit": 500.0}),
                    ],
                }
            )
        )
        entry.action_post()
        self.categ.with_company(self.parent).property_stock_valuation_account_id = account
        self.categ.with_company(self.branch).property_stock_valuation_account_id = account

        self.assertEqual(self.branch.get_inventory_accounting_value()[account], 500.0)
        self.assertFalse(self.parent.get_inventory_accounting_value().get(account))

    def test_product_of_a_branch_takes_the_average(self):
        self.product.company_id = self.branch
        self._receive(self.branch, self.branch_warehouse, 10, 100.0)
        self._receive(self.branch, self.branch_warehouse, 10, 200.0)
        self.assertEqual(self._costs(), (150.0, 150.0))

    def test_manual_cost_of_a_product_of_a_branch(self):
        """The next purchase starts from the cost set by hand on the parent."""
        self.product.company_id = self.branch
        self._receive(self.branch, self.branch_warehouse, 10, 100.0)
        self.product.with_company(self.parent).standard_price = 130.0
        self.assertEqual(self._costs(), (130.0, 130.0))
        # The core skips a receipt done in the same second as the manual cost.
        with freeze_time(fields.Datetime.now() + timedelta(minutes=1)):
            self._receive(self.branch, self.branch_warehouse, 10, 200.0)
        self.assertEqual(self._costs(), (165.0, 165.0))

    def _stock_without_sharing(self, branch_method):
        """10 units at 100 on the parent and 10 at 200 on the branch, each with its own cost."""
        categ = self.categ.with_company(self.parent).copy({"shared_to_branches": "none"})
        categ.property_cost_method = "average"
        categ.with_company(self.branch).property_cost_method = branch_method
        self.product.with_company(self.parent).categ_id = categ
        self._receive(self.parent, self.parent_warehouse, 10, 100.0)
        self._receive(self.branch, self.branch_warehouse, 10, 200.0)
        self.assertEqual(self._costs()[0], 100.0)
        return categ

    def test_product_with_stock_moves_to_a_unified_category(self):
        self._stock_without_sharing("average")
        self.product.with_company(self.parent).categ_id = self.categ
        self.assertEqual(self._costs(), (150.0, 150.0))

    def test_category_with_stock_becomes_unified(self):
        for branch_method in ("average", "standard"):
            with self.subTest(branch_method=branch_method):
                self.product = self.product.with_company(self.parent).create(
                    {"name": "With stock PC132117", "is_storable": True, "categ_id": self.categ.id}
                )
                categ = self._stock_without_sharing(branch_method)
                categ.with_company(self.parent).shared_to_branches = "group_cost"
                self.assertEqual(self._costs(), (150.0, 150.0))

    def _produce(self, quantity, component):
        product = self.product.with_company(self.parent).create(
            {"name": "Produced PC132117", "is_storable": True, "categ_id": self.categ.id}
        )
        bom = self.env["mrp.bom"].create(
            {
                "product_tmpl_id": product.product_tmpl_id.id,
                "company_id": self.branch.id,
                "bom_line_ids": [Command.create({"product_id": component.id, "product_qty": 2})],
            }
        )
        production = (
            self.env["mrp.production"]
            .with_company(self.branch)
            .create(
                {
                    "product_id": product.id,
                    "product_qty": quantity,
                    "bom_id": bom.id,
                    "company_id": self.branch.id,
                }
            )
        )
        production.action_confirm()
        production.qty_producing = quantity
        for move in production.move_raw_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        production.button_mark_done()
        self.assertEqual(production.state, "done")
        return production

    def test_branch_production_takes_the_cost_of_its_components(self):
        if "mrp_account" not in self.env.registry._init_modules:
            self.skipTest("mrp_account is not installed")
        component = self.product
        receipt = self._receive(self.branch, self.branch_warehouse, 10, 50.0)
        production = self._produce(3, component)
        self.product = production.product_id
        with self.subTest("produced"):
            self.assertEqual(production.move_finished_ids.value, 300.0)
            self.assertEqual(self._costs(), (100.0, 100.0))
        receipt.value_manual = 600.0
        with self.subTest("the receipt of the component is corrected"):
            self.assertEqual(production.move_finished_ids.value, 360.0)
            self.assertEqual(self._costs(), (120.0, 120.0))
