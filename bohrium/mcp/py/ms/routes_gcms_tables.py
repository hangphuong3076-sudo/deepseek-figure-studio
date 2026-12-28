"""Contract 1: import existing peak tables; no analysis/confirmation step."""
from . import route
from .peak_tables import import_request


@route("gcms/peak-table/import")
def import_peak_table(body, ctx):
    return import_request(body)
