import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """'Parent's cost' (parent_cost) becomes 'Unified cost' (group_cost).

    The branches no longer keep a copy of the root's cost history: they read it from
    the root. The copies made for those categories are removed.
    """
    cr.execute(
        """
        UPDATE product_category
           SET shared_to_branches = (
                   SELECT jsonb_object_agg(
                              key, CASE WHEN value = '"parent_cost"' THEN '"group_cost"'::jsonb ELSE value END
                          )
                     FROM jsonb_each(shared_to_branches)
               )
         WHERE EXISTS (SELECT 1 FROM jsonb_each_text(shared_to_branches) WHERE value = 'parent_cost')
     RETURNING id
        """
    )
    categ_ids = [row[0] for row in cr.fetchall()]
    if not categ_ids:
        return
    _logger.info("Categories moved from 'parent_cost' to 'group_cost': %s", categ_ids)

    cr.execute(
        """
        DELETE FROM product_value pv
         USING product_product pp, product_template pt, res_company c
         WHERE pv.product_id = pp.id
           AND pp.product_tmpl_id = pt.id
           AND pv.company_id = c.id
           AND c.parent_id IS NOT NULL
           AND pv.move_id IS NULL
           AND pv.lot_id IS NULL
           AND pt.categ_id = ANY(%s)
        """,
        [categ_ids],
    )
    _logger.info("Cost history copies removed from the branches: %s", cr.rowcount)
