"""Shared warehouse options, evaluated per request rather than at import time."""
import uuid

BUILTIN_WAREHOUSES = [('PP1', 'PP1 · Азия Грейт'), ('PP2', 'PP2 · Rapida')]


def warehouse_code():
    return uuid.uuid4().hex


def warehouse_choices():
    from .models import Warehouse
    return BUILTIN_WAREHOUSES + list(Warehouse.objects.values_list('code', 'name'))


def warehouse_exists(code):
    from .models import Warehouse
    return code in dict(BUILTIN_WAREHOUSES) or Warehouse.objects.filter(code=code).exists()
