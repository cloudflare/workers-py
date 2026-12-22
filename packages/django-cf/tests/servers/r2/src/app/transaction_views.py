"""Endpoints exercising transactions, locking and value conversion on the real binding."""

import asyncio
import traceback
import uuid
from functools import wraps

from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.http import JsonResponse
from django.urls import path

from .models import BankTransaction


def reports_errors(view):
    @wraps(view)
    def wrapper(request):
        try:
            return JsonResponse(view(request))
        except Exception as exc:
            traceback.print_exc()
            return JsonResponse({"status": "error", "message": repr(exc)}, status=500)

    return wrapper


def make(description, **extra):
    return BankTransaction.objects.create(
        description=description,
        balance=1,
        value_date="2025-01-15",
        movement_date="2025-01-15",
        **extra,
    )


def pause(seconds):
    """Yield to other requests in this isolate, as any awaited binding call does."""
    from pyodide.ffi import run_sync

    run_sync(asyncio.sleep(seconds))


def connection_id():
    """Not id(): separate Worker instances put their connections at the same address."""
    wrapper = connection._connections[connection._alias]
    if not hasattr(wrapper, "test_id"):
        wrapper.test_id = uuid.uuid4().hex
    return wrapper.test_id


def query(sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchall()


@reports_errors
def atomic_view(request):
    integrity_error = None
    BankTransaction.objects.all().delete()
    kept = make("kept")
    try:
        with transaction.atomic():
            make("rolled back")
            BankTransaction.objects.filter(pk=kept.pk).update(description="changed")
            BankTransaction.objects.filter(pk=kept.pk).delete()
            logged = query("SELECT COUNT(*) FROM _dcf_undo")[0][0]
            raise RuntimeError
    except RuntimeError:
        pass
    with transaction.atomic():
        make("committed")
        try:
            with transaction.atomic():
                make("savepoint")
                make("duplicate", pk=kept.pk)
        except IntegrityError as exc:
            integrity_error = str(exc)
    return {
        "descriptions": sorted(
            BankTransaction.objects.values_list("description", flat=True)
        ),
        "integrity_error": integrity_error,
        "logged_in_transaction": logged,
        "undo_rows": query("SELECT COUNT(*) FROM _dcf_undo")[0][0],
    }


@reports_errors
def types_view(request):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT %s, %s, %s, %s, %s, %s, 'a%%b'",
            [None, True, 2**40, 1.5, "text", b"\x00\xffbytes"],
        )
        columns = [column[0] for column in cursor.description]
        row = cursor.fetchone()
    return {
        "types": [type(value).__name__ for value in row],
        "blob_ok": row[5] == b"\x00\xffbytes",
        "values": [row[0], row[1], row[2], row[3], row[4], row[6]],
        "column_count": len(columns),
        "big_integer": str(query("SELECT 9223372036854775807")[0][0]),
        "extract_count": BankTransaction.objects.filter(
            created_at__hour__gte=0, created_at__year__gt=2000
        ).count(),
    }


@reports_errors
def counter_reset_view(request):
    BankTransaction.objects.all().delete()
    make("counter")
    return {"status": "success"}


@reports_errors
def counter_view(request):
    """Increment the counter in a slow transaction; ?mode= f|select_for_update, ?fail=1 to roll back."""
    counter = BankTransaction.objects.filter(description="counter")
    connection_ids = {connection_id()}
    try:
        with transaction.atomic():
            if request.GET.get("mode") == "select_for_update":
                row = counter.select_for_update().get()
                pause(0.2)
                row.balance += 1
                row.save()
            else:
                counter.update(balance=F("balance") + 1)
            pause(0.2)
            connection_ids.add(connection_id())
            if request.GET.get("fail"):
                raise RuntimeError
    except RuntimeError:
        pass
    return {
        "connection_ids": sorted(connection_ids),
        "balance": int(counter.get().balance),
    }


@reports_errors
def abandon_view(request):
    """Leave a transaction open, as a Worker killed mid-request would, with its lease used up."""
    counter = BankTransaction.objects.filter(description="counter")
    connection.set_autocommit(False)
    counter.update(balance=99)
    seen = int(counter.get().balance)
    connection.connection.driver.run_batch([("UPDATE _dcf_lock SET expires = 0", [])])
    connection.connection = None
    connection.close()
    return {"uncommitted_balance": seen}


urlpatterns = [
    path("__abandon__/", abandon_view),
    path("__atomic_test__/", atomic_view),
    path("__orm_types_test__/", types_view),
    path("__counter_reset__/", counter_reset_view),
    path("__counter__/", counter_view),
]
