##############################################################################
#
#    Copyright (C) 2015  ADHOC SA  (http://www.adhoc.com.ar)
#    All Rights Reserved.
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
{
    "name": "Stock Account Multicompany Usability",
    "version": "20.0.1.0.0",
    "author": "ADHOC SA",
    "website": "www.adhoc.com.ar",
    "license": "AGPL-3",
    "depends": [
        "sale_stock",
        "stock_account",
        "account_multicompany_ux",
    ],
    "data": [
        "security/stock_account_multicompany_ux_security.xml",
        "security/ir.access.csv",
        "data/ir_default.xml",
        "views/product_category_views.xml",
        "views/product_views.xml",
        "views/res_company_views.xml",
    ],
    "demo": [],
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "auto_install": True,
}
