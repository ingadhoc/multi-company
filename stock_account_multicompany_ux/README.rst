.. |company| replace:: ADHOC SA

.. |company_logo| image:: https://raw.githubusercontent.com/ingadhoc/maintainer-tools/master/resources/adhoc-logo.png
   :alt: ADHOC SA
   :target: https://www.adhoc.com.ar

.. |icon| image:: https://raw.githubusercontent.com/ingadhoc/maintainer-tools/master/resources/adhoc-icon.png

.. image:: https://img.shields.io/badge/license-AGPL--3-blue.png
   :target: https://www.gnu.org/licenses/agpl
   :alt: License: AGPL-3

====================================
Stock Account Multicompany Usability
====================================

Extends the stock integration for multi-company setups where a parent company has
one or more branch companies. Two independent features: **Shared Stock Valuation
to Branches**, to keep one cost for the whole group; and
**Branch Stock**, which lets a user see where the group's stock is, without
changing the quantity on hand of their own company.

Features
--------

- **Shared Stock Valuation to Branches** (``product.category``): company-dependent
  selection, edited on the parent company and synced to all its branches, with two
  options:

  - **Not shared**: the parent and each branch value their stock on their own. A
    branch that sells from another company's warehouse takes the cost of that
    delivery, as in standard Odoo.
  - **Unified cost**: one cost for the whole group, computed on the parent. With an
    average cost, Odoo's own average runs over the moves and the quantities of every
    company of the group, so a purchase or a landed cost of any company moves it.
    Transfers inside the group (chained moves, sales and purchases between its
    companies, and their returns) are left out: they do not change the cost, and the
    units in transit still count. The branches are valued at standard cost with the
    group's cost and take the parent's inventory valuation (periodic or perpetual),
    which can be changed on each branch. They keep no cost history: a valuation at a date takes the group's cost at that date
    from the parent. Branches with and without a warehouse can be in the same group.
    With FIFO there is one stack for the group: a sale of any company takes its oldest
    units, transfers go out at the group's cost, and the units left are worth the same on
    every company, so the closing adjusts between them as with the average cost. Lot
    valuation is not covered.

  The upgrade from 19.0 turns "Parent's cost, stock on the branches" into "Unified
  cost", and "Stock on the parent" into "Not shared".

- **Locked on branches**: while a category is shared, a branch cannot change its
  costing method nor the cost of its products. To configure a branch on its own, set
  the field to "Not shared" on the parent company.

- **Count Cost of Goods Sold on the Company that Delivers** (``res.company``): for a
  branch that is the same business as its parent company, for example one that only
  invoices. It is suggested from the tax ID (empty, or the parent's one). Changing it on a
  branch with invoices shows a warning: the next closing also adjusts the previous ones.

- **Accounting value on the company that delivered**
  (``res.company.get_inventory_accounting_value``): when a company invoices what another
  one delivered, and both have the option above, the inventory valuation and its
  closing count that cost of goods sold on the company that delivered. A vendor bill
  counts in the same way on the company that received the goods. It is decided
  sale by sale, and a line delivered from several companies is split by the value each
  one delivered. Invoices without a sales order, and point of sale orders, are not
  covered: their cost stays on the company that invoices.

- **Cost of goods sold for branch users** (``account.move.line``): the invoice takes the
  cost of the delivery also when the user cannot access the company that delivered.

- **Branch Stock** (``stock.location``, ``stock.quant`` access restrictions): new privilege
  that lets a user read the locations and quants of the whole parent/branches scheme,
  so the stock detail breakdowns list every warehouse of the group even for companies
  the user cannot access. The **quantity on hand stays unchanged** — it keeps showing
  only the user's own companies, because it is scoped by the active companies and not
  by the access restrictions. The intent is that a salesperson sells from their own branch
  first and only checks the rest of the group when their own stock is not enough.

  Only **read** access is widened. Odoo's company restrictions on those two models keep
  governing write, create and unlink with their original strict domain, so the user
  cannot touch the other companies' records. Their read operation is turned off so
  that the restrictions above are the ones that apply, and ``uninstall_hook`` restores it.

Installation
============

To install this module, you need to:

#. Install ``account_multicompany_ux``, ``sale_stock`` and ``stock_account`` (declared as
   dependencies; they are installed automatically).
#. Install this module.

.. note::
   The stock detail breakdowns themselves come from ``product_stock_by_location``
   (product list and kanban) and ``sale_stock_ux`` (sale order line). They are not
   dependencies: without them the privilege simply has nothing to widen.

Configuration
=============

#. On the **parent** company, open **Inventory → Configuration → Product
   Categories** and edit the category you want to share.
#. In the *Accounting* tab, set **Shared Stock Valuation to Branches**.
#. Save. The option reaches every branch of the group.
#. On each branch, review **Count Cost of Goods Sold on the Company that Delivers**
   (**Settings → Users & Companies → Companies**).

.. note::
   The **Shared Stock Valuation to Branches** field is only visible when
   multi-company mode is active and the current company is *not* a branch
   (i.e. it has no parent company).

To grant the **Branch Stock** privilege:

#. Open **Settings → Users & Companies → Users** and edit the user.
#. In the *Access Rights* tab, under **Supply Chain**, set **Branch Stock** to
   *All Branches*. The default, *Own company only*, keeps Odoo's native
   behaviour.

Bug Tracker
===========

Bugs are tracked on `GitHub Issues <https://github.com/ingadhoc/multi-company/issues>`_.

Credits
=======

Authors
~~~~~~~

* |company|
