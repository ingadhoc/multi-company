from datetime import timedelta

from odoo import Command, fields
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestGroupCostFifo(TransactionCase):
    """'Unified cost' with FIFO on the parent: one stack for the whole group, and the units
    left are worth the same on every company."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.env["res.company"].create({"name": "Parent Co GFI"})
        cls.branch = cls.env["res.company"].create({"name": "Branch Co GFI", "parent_id": cls.parent.id})
        cls.env.user.company_ids = [Command.link(cls.parent.id), Command.link(cls.branch.id)]
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.parent.id, cls.branch.id]))
        cls.stock = {
            company: cls.env["stock.warehouse"].search([("company_id", "=", company.id)]).lot_stock_id
            for company in (cls.parent, cls.branch)
        }
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.transit_location = cls.env.ref("stock.stock_location_inter_company")
        cls.categ = cls._create_category("fifo", "group_cost")
        cls.product = cls._create_product(cls.categ)

    @classmethod
    def _create_category(cls, cost_method, shared):
        return (
            cls.env["product.category"]
            .with_company(cls.parent)
            .create(
                {
                    "name": f"{cost_method} {shared} GFI",
                    "property_cost_method": cost_method,
                    "property_valuation": "periodic",
                    "shared_to_branches": shared,
                }
            )
        )

    @classmethod
    def _create_product(cls, categ):
        return (
            cls.env["product.product"]
            .with_company(cls.parent)
            .create({"name": "Product GFI", "is_storable": True, "categ_id": categ.id})
        )

    def _new(self, company, source, dest, quantity, **vals):
        move = (
            self.env["stock.move"]
            .with_company(company)
            .create(
                {
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "location_id": source.id,
                    "location_dest_id": dest.id,
                    "product_uom_qty": quantity,
                    **vals,
                }
            )
        )
        move._action_confirm()
        return move

    def _done(self, move):
        move._action_assign()
        move.quantity = move.product_uom_qty
        move.picked = True
        move._action_done()
        return move

    def _in(self, company, quantity, unit_cost):
        return self._done(
            self._new(
                company,
                self.supplier_location,
                self.stock[company],
                quantity,
                price_unit=unit_cost,
                value_manual=unit_cost * quantity,
            )
        )

    def _out(self, company, quantity, **vals):
        return self._done(self._new(company, self.stock[company], self.customer_location, quantity, **vals))

    def _send(self, source, dest, quantity, **vals):
        arrival = self._new(dest, self.transit_location, self.stock[dest], quantity)
        sent = self._new(
            source,
            self.stock[source],
            self.transit_location,
            quantity,
            move_dest_ids=[Command.link(arrival.id)],
            **vals,
        )
        return self._done(sent), arrival

    def _costs(self):
        return tuple(self.product.with_company(c).standard_price for c in (self.parent, self.branch))

    def _values(self, at_date=None):
        """Value of the stock of the parent and of the branch, each on its own."""
        self.env.invalidate_all()
        return tuple(
            round(
                self.product.with_company(c).with_context(allowed_company_ids=c.ids, to_date=at_date).total_value,
                2,
            )
            for c in (self.parent, self.branch)
        )

    def _later(self):
        return fields.Datetime.now() + timedelta(seconds=5)

    def test_every_company_takes_from_one_stack(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        sales = self._out(self.parent, 4), self._out(self.branch, 4)
        self.assertEqual([sale.value for sale in sales], [-400, -400])
        # 2 units at 100 and 10 at 200 are left, 6 on each company.
        self.assertEqual(self._values(), (1100, 1100))
        self.assertEqual(self._values(self._later()), (1100, 1100), "The closing takes the same value")
        # 2 at 100 and 4 at 200.
        self.assertEqual(self._out(self.branch, 6).value, -1000)
        self.assertEqual(self._costs(), (200, 200))
        self.assertEqual(self._values(), (1200, 0))

    def test_parent_without_stock(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        self._out(self.parent, 10)
        self.assertEqual(self._costs(), (200, 200))
        self.assertEqual(self._out(self.branch, 4).value, -800)
        self.assertEqual(self._values(), (0, 1200))
        self.assertEqual(self._values(self._later()), (0, 1200))

    def test_value_at_a_past_date(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        self.env["stock.move"].search([("product_id", "=", self.product.id)]).date = self._later() - timedelta(days=5)
        self._out(self.parent, 10)
        self.assertEqual(self._values(self._later() - timedelta(days=2)), (1500, 1500))
        self.assertEqual(self._values(), (0, 2000))

    def test_transfer_takes_nothing_from_the_stack(self):
        self._in(self.parent, 10, 100)
        self._in(self.parent, 10, 200)
        sent, arrival = self._send(self.parent, self.branch, 10)
        self.assertEqual(sent.value, -1500, "It goes out at the group's cost")
        self.assertEqual(self._costs(), (150, 150))
        with self.subTest("a sale while the units travel"):
            self.assertEqual(self._out(self.parent, 5).value, -500)
        self._done(arrival)
        self.assertEqual(arrival.value, 1500)
        with self.subTest("a sale after the units arrive"):
            self.assertEqual(self._out(self.branch, 10).value, -1500)
        self.assertEqual(self._values(), (1000, 0))
        with self.subTest("the transfer is not replayed"):
            self.assertEqual((sent.value, arrival.value), (-1500, 1500))

    def test_returned_transfer(self):
        self._in(self.parent, 10, 100)
        _sent, arrival = self._send(self.parent, self.branch, 5)
        self._done(arrival)
        self._in(self.parent, 10, 200)
        _back, back_arrival = self._send(self.branch, self.parent, 5, origin_returned_move_id=arrival.id)
        self._done(back_arrival)
        self.assertEqual(self._out(self.parent, 10).value, -1000)
        self.assertEqual(self._costs(), (200, 200))

    def test_corrected_receipt_reprices_the_sale_of_another_company(self):
        receipt = self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        sale = self._out(self.branch, 10)
        self.assertEqual(sale.value, -1000)
        for company in (self.parent, self.branch):
            with self.subTest(active=company.name):
                receipt.with_company(company).value_manual = 1300 if company == self.parent else 1500
                self.assertEqual(sale.value, -receipt.value)
                self.assertEqual(self._values(), (2000, 0))

    def test_backdated_receipt(self):
        self._in(self.parent, 10, 100)
        sale = self._out(self.parent, 8)
        receipt = self._in(self.branch, 10, 200)
        self.assertEqual(sale.value, -800)
        receipt.date = fields.Datetime.now() - timedelta(days=15)
        self.assertEqual(sale.value, -1600)
        self.assertEqual(sum(self._values()), 1400)

    def test_corrected_sale_quantity(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        sale = self._out(self.branch, 10)
        next_sale = self._out(self.parent, 10)
        self.assertEqual((sale.value, next_sale.value), (-1000, -2000))
        sale.quantity = 5
        self.assertEqual((sale.value, next_sale.value), (-500, -1500))
        self.assertEqual(sum(self._values()), 1000)

    def test_sale_without_stock_takes_the_next_receipt(self):
        self._in(self.parent, 10, 100)
        sale = self._out(self.branch, 15)
        self.assertEqual(sale.value, -1500)
        self._in(self.parent, 10, 200)
        self.assertEqual(sale.value, -2000, "10 at 100 and 5 at 200")
        self.assertEqual(sum(self._values()), 1000)

    def test_customer_return(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        sale = self._out(self.branch, 4)
        back = self._done(
            self._new(self.branch, self.customer_location, self.stock[self.branch], 4, origin_returned_move_id=sale.id)
        )
        self.assertEqual(back.value, 400)
        self.assertEqual(sum(self._values()), 3000)

    def test_remaining_quantity_of_each_receipt(self):
        first, second = self._in(self.parent, 10, 100), self._in(self.branch, 10, 200)
        self._out(self.branch, 10)
        self.env.invalidate_all()
        self.assertEqual((first.remaining_qty, second.remaining_qty), (0, 10))

    def test_category_with_stock_becomes_unified(self):
        categ = self._create_category("fifo", "none")
        categ.with_company(self.branch).property_cost_method = "fifo"
        self.product = self._create_product(categ)
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        self.assertEqual(self._costs()[0], 100)
        categ.shared_to_branches = "group_cost"
        self.assertEqual(self._costs(), (150, 150))
        self.assertEqual(self._out(self.branch, 10).value, -1000)

    def test_average_and_fifo_change(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        self._out(self.parent, 5)
        self.assertAlmostEqual(self._costs()[1], 2500 / 15, places=2)
        self.categ.property_cost_method = "average"
        self.assertEqual(self._costs(), (150, 150))

    def test_same_as_one_company(self):
        """The group gives the numbers standard FIFO gives with every move on one company."""
        steps = [("in", 10, 100), ("in", 10, 200), ("out", 15), ("in", 5, 300), ("out", 7), ("out", 6), ("in", 9, 50)]
        single = self._create_product(self._create_category("fifo", "none"))
        grouped = self.product
        results = {}
        for product in (single, grouped):
            self.product = product
            values = []
            for index, (kind, *args) in enumerate(steps):
                company = self.branch if product == grouped and index % 2 else self.parent
                move = self._in(company, *args) if kind == "in" else self._out(company, *args)
                values.append(move)
            results[product] = [move.value for move in values], round(sum(self._values()), 2)
        self.assertEqual(results[grouped], results[single])

    def test_user_of_the_branch_only(self):
        self._in(self.parent, 10, 100)
        self._in(self.branch, 10, 200)
        user = new_test_user(
            self.env,
            login="branch_gfi",
            groups="stock.group_stock_user",
            company_id=self.branch.id,
            company_ids=[Command.set(self.branch.ids)],
        )
        move = self._new(self.branch, self.stock[self.branch], self.customer_location, 12)
        self.env.invalidate_all()
        self._done(move.with_user(user).with_context(allowed_company_ids=self.branch.ids))
        self.assertEqual(move.value, -1400)
        self.assertEqual(self._costs(), (200, 200))

    def test_mixed_methods_in_one_batch(self):
        average = self._create_product(self._create_category("average", "group_cost"))
        fifo = self.product
        for company, cost in ((self.parent, 100), (self.branch, 200)):
            moves = self.env["stock.move"]
            for product in (fifo, average):
                self.product = product
                moves |= self._new(
                    company,
                    self.supplier_location,
                    self.stock[company],
                    10,
                    price_unit=cost,
                    value_manual=cost * 10,
                )
            self._done_batch(moves)
        outs = self.env["stock.move"]
        for product in (fifo, average):
            self.product = product
            outs |= self._new(self.branch, self.stock[self.branch], self.customer_location, 10)
        self._done_batch(outs)
        self.assertEqual({move.product_id: move.value for move in outs}, {fifo: -1000, average: -1500})

    def _done_batch(self, moves):
        moves._action_assign()
        for move in moves:
            move.quantity = move.product_uom_qty
        moves.picked = True
        moves._action_done()

    def _produce(self, component, categ):
        """The branch produces 3 units, with 2 units of the component each."""
        product = self._create_product(categ)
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
            .create({"product_id": product.id, "product_qty": 3, "bom_id": bom.id, "company_id": self.branch.id})
        )
        production.action_confirm()
        production.qty_producing = 3
        for move in production.move_raw_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        production.button_mark_done()
        return production

    def test_branch_production_follows_its_components(self):
        """Also when the parent sold the component: then the core does the replay."""
        if "mrp_account" not in self.env.registry._init_modules:
            self.skipTest("mrp_account is not installed")
        average = self._create_category("average", "group_cost")
        for categ, before, after in ((self.categ, 300, 480), (average, 390, 480)):
            with self.subTest(cost_method=categ.property_cost_method):
                component = self.product = self._create_product(categ)
                receipt = self._in(self.parent, 10, 50)
                self._in(self.branch, 10, 80)
                self._out(self.parent, 4)
                production = self._produce(component, categ)
                self.product = production.product_id
                self.assertEqual((production.move_finished_ids.value, self._costs()[0]), (before, before / 3))
                receipt.value_manual = 800
                self.assertEqual((production.move_finished_ids.value, self._costs()[0]), (after, after / 3))
