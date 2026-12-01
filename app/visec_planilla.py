"""Qué CTG ya se informaron con la planilla de Visec (carga manual).

Separado del estado de Visec por API (`visec_api.py`): son dos caminos
distintos y marcar algo en uno no tiene que tocar el otro.

- Fecha de corte, por tipo (ingresos / egresos): todo lo anterior se da por
  informado. Se fija una vez con "Marcar como informado hasta hoy", así la
  propuesta no trae meses de movimientos viejos.
- Marcas por CTG: "informada" (salió en una planilla o se marcó a mano) o
  "pendiente" (se desmarcó: vuelve a proponerse aunque sea anterior al corte).
- Historial: cada planilla generada, cada marca y cada corte, con quién y
  cuándo. Es de solo agregar (una línea JSON por evento).

La propuesta son los movimientos del ERP posteriores al corte que no están
marcados como informados, más los que se desmarcaron a mano.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path

from . import oracle
from .config import config

log = logging.getLogger(__name__)

DIR = Path(os.getenv("VISEC_PLANILLA_DIR", "/data/visec_planilla"))
ESTADO = DIR / "estado.json"
CORTES = DIR / "cortes.json"
HISTORIAL = DIR / "historial.jsonl"

INGRESOS, EGRESOS = "ingresos", "egresos"
TIPOS = (INGRESOS, EGRESOS)
INFORMADA, PENDIENTE = "informada", "pendiente"
FORMATO = "%Y-%m-%d %H:%M:%S"

_lock = threading.Lock()


def clave(ctg: str, tipo: str) -> str:
    """Un CTG puede ser ingreso en una planta y egreso en otra: van separados."""
    return f"{ctg}-egreso" if tipo == EGRESOS else ctg


def _leer(ruta: Path) -> dict:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        log.error("%s está dañado: se ignora", ruta)
        return {}


def _escribir(ruta: Path, datos: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    temporal.replace(ruta)


def _anotar_historial(quien: str, accion: str, tipo: str, ctgs: list[str], detalle: str = "") -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    linea = {"cuando": datetime.now().strftime(FORMATO), "quien": quien, "accion": accion,
             "tipo": tipo, "ctgs": ctgs, "detalle": detalle}
    with HISTORIAL.open("a", encoding="utf-8") as archivo:
        archivo.write(json.dumps(linea, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Corte
# ---------------------------------------------------------------------------

def corte(tipo: str) -> dict | None:
    """{"hasta": datetime, "quien": str} o None si nunca se fijó."""
    dato = _leer(CORTES).get(tipo)
    if not dato:
        return None
    try:
        return {"hasta": datetime.strptime(dato["hasta"], FORMATO), "quien": dato.get("quien", "")}
    except (KeyError, ValueError):
        return None


def fijar_corte(tipo: str, quien: str, hasta: datetime | None = None) -> datetime:
    hasta = (hasta or datetime.now()).replace(microsecond=0)
    with _lock:
        cortes = _leer(CORTES)
        anterior = cortes.get(tipo, {}).get("hasta", "")
        cortes[tipo] = {"hasta": hasta.strftime(FORMATO), "quien": quien}
        _escribir(CORTES, cortes)
        _anotar_historial(quien, "corte", tipo, [],
                          f"Todo lo anterior al {hasta:%d/%m/%Y %H:%M} se da por informado"
                          + (f" (antes: {anterior})" if anterior else ""))
    log.info("Planilla Visec: corte de %s fijado en %s por %s", tipo, hasta, quien)
    return hasta


# ---------------------------------------------------------------------------
# Marcas
# ---------------------------------------------------------------------------

def estado() -> dict:
    return _leer(ESTADO)


def marcar(ctgs: list[str], tipo: str, informada: bool, quien: str, origen: str = "a mano") -> int:
    """Marca los CTG como informados o pendientes. Devuelve cuántos marcó."""
    ctgs = list(dict.fromkeys(c for c in ctgs if oracle.CTG.fullmatch(c)))
    if not ctgs:
        return 0
    nuevo = INFORMADA if informada else PENDIENTE
    ahora = datetime.now().strftime(FORMATO)
    with _lock:
        datos = estado()
        for ctg in ctgs:
            datos[clave(ctg, tipo)] = {"estado": nuevo, "cuando": ahora, "quien": quien, "origen": origen}
        _escribir(ESTADO, datos)
        _anotar_historial(quien, nuevo, tipo, ctgs, origen)
    log.info("Planilla Visec: %s %s de %s marcados como %s (%s)", quien, len(ctgs), tipo, nuevo, origen)
    return len(ctgs)


def informada(ctg: str, tipo: str, datos: dict | None = None) -> bool:
    return (datos if datos is not None else estado()).get(clave(ctg, tipo), {}).get("estado") == INFORMADA


def historial(limite: int = 300) -> list[dict]:
    """Los últimos eventos, el más nuevo primero."""
    try:
        lineas = HISTORIAL.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    eventos = []
    for linea in reversed(lineas[-limite:]):
        try:
            evento = json.loads(linea)
            evento["cuando"] = datetime.strptime(evento["cuando"], FORMATO)
            eventos.append(evento)
        except (ValueError, KeyError):
            continue
    return eventos


# ---------------------------------------------------------------------------
# Propuesta
# ---------------------------------------------------------------------------

def propuestos(tipo: str) -> list[dict]:
    """Los movimientos del ERP sin informar: los posteriores al corte que no
    estén marcados, más los que se desmarcaron a mano (aunque sean anteriores).

    Sin corte no propone nada: traería todo el historial del ERP. Levanta
    oracle.ErrorOracle si el ERP no responde.
    """
    datos_corte = corte(tipo)
    if not datos_corte:
        return []
    egresos = tipo == EGRESOS
    marcas = estado()
    filas = oracle.buscar_visec(desde=datos_corte["hasta"], hasta=datetime.now(),
                                especies=config.visec_api_especies, egresos=egresos)
    desmarcados = [k.removesuffix("-egreso") for k, d in marcas.items()
                   if d.get("estado") == PENDIENTE and k.endswith("-egreso") == egresos]
    if desmarcados:
        filas += oracle.buscar_visec(ctgs=desmarcados, egresos=egresos)

    resultado, vistos = [], set()
    for fila in filas:
        ctg = fila.get("ctg", "")
        if not ctg or ctg in vistos or informada(ctg, tipo, marcas):
            continue
        vistos.add(ctg)
        fila["desmarcada"] = marcas.get(clave(ctg, tipo), {}).get("estado") == PENDIENTE
        fila["kilos"] = fila.get("peso_carga") if egresos else fila.get("peso_ingreso_stock")
        resultado.append(fila)
    resultado.sort(key=lambda f: f.get("fecha_movimiento") or datetime.min)
    return resultado


def propios_del_erp(ctgs: list[str], tipo: str) -> dict[str, dict]:
    """Para los CTG elegidos de la propuesta: los datos del sistema que la
    planilla toma del ERP (fecha, peso a stock, estimado, RENSPA), con las
    mismas claves que el archivo de la consulta."""
    if not ctgs:
        return {}
    campos = ("fecha_movimiento",) if tipo == EGRESOS else (
        "fecha_movimiento", "peso_ingreso_stock", "kilos_estimados", "renspa")
    propios = {}
    for fila in oracle.buscar_visec(ctgs=ctgs, egresos=tipo == EGRESOS):
        propios.setdefault(fila["ctg"], {c: fila[c] for c in campos if fila.get(c) not in (None, "")})
    return propios
