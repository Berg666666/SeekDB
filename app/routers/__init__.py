"""HTTP routers included by the application."""

from . import admin, auth, books, borrow, home, search

ROUTERS = (home.router, auth.router, books.router, search.router,
           borrow.router, admin.router)
