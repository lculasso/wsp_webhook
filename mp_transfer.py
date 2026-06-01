#!/usr/bin/env python3
"""
MercadoPago — Transferencia bancaria a CBU/CVU agendado vía API REST.

Uso rápido:
    python mp_transfer.py user                               # datos del usuario autenticado
    python mp_transfer.py list-accounts                      # cuentas bancarias agendadas
    python mp_transfer.py transfer --bank-account-id 123 \
        --amount 1500 --reference TRANS-001
    python mp_transfer.py status --id 456                    # estado de transferencia

Requiere:
    MP_ACCESS_TOKEN en .env o variable de entorno.
    El token debe tener scope 'transfers' habilitado en la app de MP.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import uuid

import requests
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)

BASE_URL = "https://api.mercadopago.com"
_MAX_RETRIES = 4


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _token() -> str:
    t = os.environ.get("MP_ACCESS_TOKEN", "").strip()
    if not t:
        raise EnvironmentError(
            "MP_ACCESS_TOKEN no está configurado. "
            "Agregalo en el archivo .env o como variable de entorno."
        )
    return t


def _headers(idempotency_key: str | None = None) -> dict[str, str]:
    h: dict[str, str] = {
        "Authorization": f"Bearer {_token()}",
        "Content-Type": "application/json",
    }
    if idempotency_key:
        h["X-Idempotency-Key"] = idempotency_key
    return h


def _call(method: str, path: str, **kwargs) -> dict:
    """Realiza la llamada HTTP con retry exponencial en 429/5xx."""
    url = BASE_URL + path
    response: requests.Response | None = None
    for attempt in range(_MAX_RETRIES):
        response = requests.request(method, url, timeout=30, **kwargs)
        if response.status_code == 429 or response.status_code >= 500:
            wait = 2 ** attempt
            log.warning(
                "HTTP %s en %s — reintentando en %ss…",
                response.status_code, path, wait,
            )
            time.sleep(wait)
            continue
        try:
            data = response.json()
        except Exception:
            response.raise_for_status()
            return {}
        if not response.ok:
            msg = data.get("message") or data.get("error") or response.text
            raise requests.HTTPError(
                f"HTTP {response.status_code} [{path}]: {msg}",
                response=response,
            )
        return data
    if response is not None:
        response.raise_for_status()
    raise RuntimeError("No se pudo completar la solicitud después de los reintentos.")


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------

def get_user_info() -> dict:
    """Devuelve los datos del usuario autenticado (contiene el user_id)."""
    return _call("GET", "/v1/users/me", headers=_headers())


def list_bank_accounts(user_id: int | str) -> list[dict]:
    """
    Lista las cuentas bancarias (CBU/CVU) agendadas del usuario.

    Requiere scope 'read_bank_accounts' o equivalente en el access_token.
    """
    data = _call(
        "GET",
        f"/v1/users/{user_id}/bank-accounts",
        headers=_headers(),
    )
    if isinstance(data, list):
        return data
    return data.get("bank_accounts", data.get("results", []))


def transfer_to_bank_account(
    *,
    amount: float,
    bank_account_id: str | int,
    external_reference: str,
    description: str = "Transferencia bancaria",
    idempotency_key: str | None = None,
) -> dict:
    """
    Envía dinero a una cuenta bancaria (CBU/CVU) ya agendada en la cuenta MP.

    Parámetros
    ----------
    amount              Monto en ARS, ej: 1500.00
    bank_account_id     ID interno de la cuenta bancaria agendada en MP
                        (obtenelo con list_bank_accounts)
    external_reference  Referencia única de tu sistema (evita duplicados)
    description         Texto que aparece en el movimiento
    idempotency_key     UUID para evitar transferencias duplicadas.
                        Se genera automáticamente si no se pasa.

    Notas
    -----
    - El access_token debe tener el scope 'transfers' habilitado.
    - Cada llamada con el mismo idempotency_key devuelve la misma
      transferencia sin crear una nueva (safe retry).
    """
    if amount <= 0:
        raise ValueError(f"El monto debe ser mayor a 0 (recibido: {amount})")

    payload = {
        "amount": round(float(amount), 2),
        "currency_id": "ARS",
        "external_reference": str(external_reference),
        "description": description,
        "bank_account_id": str(bank_account_id),
    }
    idem = idempotency_key or str(uuid.uuid4())
    log.info(
        "Iniciando transferencia: $%.2f ARS → cuenta_id=%s | ref=%s | idem=%s",
        amount, bank_account_id, external_reference, idem,
    )
    result = _call("POST", "/v1/transfers", json=payload, headers=_headers(idem))
    log.info(
        "Transferencia creada — id=%s  status=%s",
        result.get("id"), result.get("status"),
    )
    return result


def get_transfer_status(transfer_id: str | int) -> dict:
    """Devuelve el estado actual de una transferencia por su ID."""
    return _call("GET", f"/v1/transfers/{transfer_id}", headers=_headers())


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cmd_user(_args) -> None:
    info = get_user_info()
    print(json.dumps(info, indent=2, ensure_ascii=False))


def _cmd_list(_args) -> None:
    user = get_user_info()
    user_id = user["id"]
    accounts = list_bank_accounts(user_id)
    if not accounts:
        print("No se encontraron cuentas bancarias agendadas.")
        return
    print(f"\n{'ID':<14} {'Tipo':<10} {'CBU/CVU':<26} {'Banco'}")
    print("─" * 72)
    for acc in accounts:
        acct_id = str(acc.get("id", ""))
        acct_type = acc.get("account_type") or acc.get("type", "")
        cbu = acc.get("cbu") or acc.get("account_number", "")
        bank = acc.get("bank_name") or acc.get("bank", "")
        print(f"{acct_id:<14} {acct_type:<10} {cbu:<26} {bank}")
    print()


def _cmd_transfer(args) -> None:
    result = transfer_to_bank_account(
        amount=args.amount,
        bank_account_id=args.bank_account_id,
        external_reference=args.reference,
        description=args.description,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


def _cmd_status(args) -> None:
    result = get_transfer_status(args.transfer_id)
    print(json.dumps(result, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="MercadoPago — Transferencia bancaria a CBU/CVU agendado",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("user", help="Mostrar datos del usuario autenticado")
    sub.add_parser("list-accounts", help="Listar cuentas bancarias agendadas")

    p_t = sub.add_parser("transfer", help="Realizar una transferencia bancaria")
    p_t.add_argument(
        "--bank-account-id", required=True,
        help="ID de la cuenta bancaria agendada (ver list-accounts)",
    )
    p_t.add_argument(
        "--amount", required=True, type=float,
        help="Monto a transferir en ARS",
    )
    p_t.add_argument(
        "--reference", required=True,
        help="Referencia única de tu sistema, ej: TRANS-20240601-001",
    )
    p_t.add_argument(
        "--description", default="Transferencia bancaria",
        help="Descripción del movimiento (default: 'Transferencia bancaria')",
    )

    p_s = sub.add_parser("status", help="Consultar estado de una transferencia")
    p_s.add_argument("--id", dest="transfer_id", required=True,
                     help="ID de la transferencia")

    args = parser.parse_args()
    dispatch = {
        "user": _cmd_user,
        "list-accounts": _cmd_list,
        "transfer": _cmd_transfer,
        "status": _cmd_status,
    }
    try:
        dispatch[args.command](args)
    except EnvironmentError as exc:
        print(f"\nError de configuración: {exc}", file=sys.stderr)
        sys.exit(1)
    except ValueError as exc:
        print(f"\nError de validación: {exc}", file=sys.stderr)
        sys.exit(1)
    except requests.HTTPError as exc:
        print(f"\nError de API: {exc}", file=sys.stderr)
        sys.exit(2)
    except requests.ConnectionError:
        print("\nError de red: no se pudo conectar con api.mercadopago.com", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
