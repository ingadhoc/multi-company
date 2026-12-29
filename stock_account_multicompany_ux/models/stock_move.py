from odoo import models
from odoo.fields import Domain


class StockMove(models.Model):
    _inherit = "stock.move"

    def _search(self, domain, offset=0, limit=None, order=None, **kwargs):
        """While the root computes a group_cost average, its moves are the group's.

        The core's average searches ('company_id', '=', root): it becomes the group,
        without the transfers inside it. Other searches are left as they are.
        """
        group_ids = self.env.context.get("group_cost_company_ids")
        if group_ids:
            root_id = self.env.company.id
            widened = False

            def widen(condition):
                nonlocal widened
                value = condition.value
                if condition.field_expr == "company_id" and (
                    (condition.operator == "=" and value == root_id)
                    or (condition.operator == "in" and list(value) == [root_id])
                ):
                    widened = True
                    return Domain("company_id", "in", group_ids)
                return condition

            self = self.with_context(group_cost_company_ids=None)  # noqa: PLW0642
            new_domain = Domain(domain).map_conditions(widen)
            if widened:
                domain = new_domain & ~self._get_intra_group_domain(group_ids)
        return super()._search(domain, offset=offset, limit=limit, order=order, **kwargs)

    def _set_value(self, recompute_date=None, skip_check=False):
        """A group_cost receipt whose units another company of the group already sold.

        The core only looks for later deliveries of the receipt's own company, and replays
        them on the active one: the root replays the group's average.
        """
        res = super()._set_value(recompute_date=recompute_date, skip_check=skip_check)
        if skip_check:
            return res
        for root, moves in self._get_group_cost_in_moves().items():
            group = root._get_cost_group()
            from_date = min([recompute_date, *moves.mapped("date")] if recompute_date else moves.mapped("date"))
            later_outs = self.sudo().search_fetch(
                Domain("product_id", "in", moves.product_id.ids)
                & Domain("company_id", "in", group.ids)
                & Domain("is_out", "=", True)
                & Domain("state", "=", "done")
                & Domain("date", ">=", from_date)
                & ~self._get_intra_group_domain(group.ids),
                ["company_id"],
            )
            # Also with deliveries of the receipt's own company: the core replays them on the
            # active company, which may not be the root.
            if later_outs:
                products = moves.product_id.sudo().with_company(root)
                res |= products._correct_inventory_valuation(from_date)
        return res

    def _get_group_cost_in_moves(self):
        """Done receipts of group_cost products valued by average, by root company."""
        by_root = {}
        for move in self.filtered(lambda m: m.is_in and m.state == "done" and not m.product_id.lot_valuated):
            root = move.company_id.root_id
            if root == move.company_id and not root.child_ids:
                continue
            product = move.product_id.with_company(root)
            if product.categ_id._get_shared_valuation(root) != "group_cost" or product.cost_method != "average":
                continue
            by_root.setdefault(root, self.browse())
            by_root[root] |= move
        return by_root

    def _get_intra_group_domain(self, group_ids):
        """Moves between companies of the group: transfers, sales and purchases between them.

        A move belongs to one company and is chained to, or done with the partner of,
        another company of the group; or it goes through the inter-company transit with no
        partner; or it returns one of those. With a contact of a company the location
        decides: through the inter-company transit it is a transfer, otherwise a sale.
        """
        companies = self.env["res.company"].sudo().browse(group_ids)
        transit = self.env.ref("stock.stock_location_inter_company", raise_if_not_found=False)
        by_transit = Domain.FALSE
        if transit:
            by_transit = Domain("location_id", "child_of", transit.id) | Domain(
                "location_dest_id", "child_of", transit.id
            )
        parts = []
        for company in companies:
            others = companies - company
            if not others:
                continue
            partner_ids = others.partner_id.ids
            parts.append(
                Domain("company_id", "=", company.id)
                & Domain.OR(
                    [
                        Domain("move_orig_ids", "any", [("company_id", "in", others.ids)]),
                        Domain("move_dest_ids", "any", [("company_id", "in", others.ids)]),
                        Domain("partner_id", "in", partner_ids),
                        Domain("picking_id.partner_id", "in", partner_ids),
                        by_transit
                        & (
                            Domain("partner_id.commercial_partner_id", "in", partner_ids)
                            | Domain("picking_id.partner_id.commercial_partner_id", "in", partner_ids)
                        ),
                    ]
                )
            )
        intra = Domain.OR(parts)
        if parts:
            intra |= (
                Domain("company_id", "in", companies.ids)
                & Domain("partner_id", "=", False)
                & (Domain("picking_id", "=", False) | Domain("picking_id.partner_id", "=", False))
                & by_transit
            )
        return intra | Domain("origin_returned_move_id", "any", intra)
