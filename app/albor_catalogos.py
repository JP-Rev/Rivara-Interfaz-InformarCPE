"""Catálogos de Albor editables: localidades, partidos y las listas de la
plantilla.

- Localidades: el catálogo que exporta Albor (AlborExcel.xlsx: ID_Localidad,
  ID_Partido, Codigo, Nombre, Codigo_Postal, Codigo_Afip). Con él, elegida la
  localidad de un campo, el partido y la provincia salen solos, y la localidad
  se puede sugerir por el código postal del campo en el ERP.
- Partidos: el catálogo trae el partido como un ID interno de Albor. Ese ID es
  33 + la posición del partido en la lista "Código partido" de la plantilla
  (verificado con las 67 que trae: Alberti, Coronel Mom y Coronel Seguí van al
  33+47 = 80, "00031 - ALBERTI"). La provincia de cada partido se deduce y se
  puede corregir a mano.
- Listas de la plantilla (cultivos, depósitos, transportistas...): se les puede
  agregar o quitar entradas. Los cambios se guardan aparte, así que volver a
  subir la plantilla no los pisa.

Todo vive en ALBOR_DIR, que se respalda con /storage.
"""

from __future__ import annotations

import io
import json
import re
import threading

from .albor import ALBOR_DIR, ErrorArchivo, _escribir_atomico, _normalizar, codigo

LOCALIDADES = ALBOR_DIR / "localidades.json"
PARTIDOS = ALBOR_DIR / "partidos.json"
EXTRAS = ALBOR_DIR / "catalogos.json"

PRIMER_ID_PARTIDO = 33
COLUMNAS_CATALOGO = ("ID_Localidad", "ID_Partido", "Codigo", "Nombre", "Codigo_Postal", "Codigo_Afip")

# Partidos con nombre que no son de Buenos Aires (código de partido -> nombre
# de la provincia en Albor). El resto de los que tienen nombre son de Buenos
# Aires; los "Sin Asignar" llevan el número de su provincia.
PROVINCIA_DE_PARTIDO = {
    "CAL": "cordoba",
    "00027": "santa fe", "00037": "santa fe", "00044": "santa fe",
    "00045": "santa fe", "00046": "santa fe",
    "GP": "la pampa", "00043": "la pampa",
    "00000": "caba",
    # 00002 "Sin Asignar" agrupa localidades de la provincia de Buenos Aires
    # (20 de Junio, 30 de Agosto...), aunque su número sea el de CABA.
    "00002": "buenos aires",
}

_lock = threading.Lock()


def _leer(ruta, vacio):
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return vacio
    except ValueError:
        return vacio


def _guardar(ruta, datos) -> None:
    ALBOR_DIR.mkdir(parents=True, exist_ok=True)
    _escribir_atomico(ruta, json.dumps(datos, ensure_ascii=False, indent=1).encode())


def solo_digitos(texto) -> str:
    """'B 6000' -> '6000': los CP vienen con y sin la letra de provincia."""
    return re.sub(r"\D", "", str(texto or ""))


# ---------------------------------------------------------------------------
# Localidades
# ---------------------------------------------------------------------------

def localidades() -> list[dict]:
    return _leer(LOCALIDADES, [])


def hay_localidades() -> bool:
    return bool(localidades())


def importar_localidades(contenido: bytes, partidos_plantilla: list[str], provincias: list[str]) -> int:
    """Carga el catálogo de Albor (reemplaza el anterior) y completa los
    partidos que todavía no estén cargados. Devuelve cuántas localidades leyó."""
    from openpyxl import load_workbook

    try:
        hoja = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True).worksheets[0]
    except Exception as e:  # no es un xlsx
        raise ErrorArchivo(f"No se pudo leer el archivo: {e}")
    filas = hoja.iter_rows(values_only=True)
    encabezado = [str(v or "").strip() for v in next(filas, [])]
    faltan = [c for c in COLUMNAS_CATALOGO if c not in encabezado]
    if faltan:
        raise ErrorArchivo("No es el catálogo de localidades de Albor: le faltan las columnas " + ", ".join(faltan))
    i = {c: encabezado.index(c) for c in COLUMNAS_CATALOGO}
    lista, vistos = [], set()
    for fila in filas:
        cod = str(fila[i["Codigo"]] or "").strip()
        if not cod or cod in vistos:
            continue
        vistos.add(cod)
        lista.append({
            "codigo": cod,
            "nombre": str(fila[i["Nombre"]] or "").strip(),
            "id_partido": str(fila[i["ID_Partido"]] or "").strip(),
            "cp": str(fila[i["Codigo_Postal"]] or "").strip(),
        })
    if not lista:
        raise ErrorArchivo("El catálogo no tiene localidades")
    with _lock:
        _guardar(LOCALIDADES, lista)
        partidos_ = partidos()
        for n, partido in enumerate(partidos_plantilla):
            partidos_.setdefault(str(PRIMER_ID_PARTIDO + n), {
                "partido": partido, "provincia": provincia_de(partido, provincias)})
        _guardar(PARTIDOS, partidos_)
    return len(lista)


def localidad(cod: str) -> dict | None:
    cod = codigo(cod or "")
    return next((l for l in localidades() if l["codigo"] == cod), None)


def texto_localidad(loc: dict) -> str:
    return f"{loc['codigo']} - {loc['nombre']}"


def guardar_localidad(cod: str, nombre: str, id_partido: str, cp: str, anterior: str = "") -> None:
    """Agrega o corrige una localidad. Con `anterior` distinto se renombra el código."""
    cod, nombre = cod.strip(), nombre.strip()
    if not cod or not nombre:
        raise ErrorArchivo("La localidad necesita código y nombre")
    if " - " in cod:
        raise ErrorArchivo("El código no puede llevar « - »")
    with _lock:
        lista = localidades()
        anterior = (anterior or cod).strip()
        if anterior != cod and any(l["codigo"] == cod for l in lista):
            raise ErrorArchivo(f"Ya hay una localidad con el código {cod}")
        nueva = {"codigo": cod, "nombre": nombre, "id_partido": id_partido.strip(), "cp": cp.strip()}
        for n, l in enumerate(lista):
            if l["codigo"] == anterior:
                lista[n] = nueva
                break
        else:
            lista.append(nueva)
        _guardar(LOCALIDADES, lista)


def borrar_localidad(cod: str) -> bool:
    with _lock:
        lista = localidades()
        nueva = [l for l in lista if l["codigo"] != cod]
        _guardar(LOCALIDADES, nueva)
    return len(nueva) != len(lista)


def candidatas_por_cp(cp) -> list[dict]:
    """Las localidades con ese código postal, las de un partido con nombre
    primero ("Sin Asignar" es la lista genérica de cada provincia)."""
    digitos = solo_digitos(cp)
    if not digitos:
        return []
    partidos_ = partidos()
    encontradas = [l for l in localidades() if solo_digitos(l["cp"]) == digitos]
    sin_asignar = lambda l: "sin asignar" in _normalizar(partidos_.get(l["id_partido"], {}).get("partido", ""))
    return sorted(encontradas, key=sin_asignar)


# ---------------------------------------------------------------------------
# Partidos
# ---------------------------------------------------------------------------

def partidos() -> dict[str, dict]:
    return _leer(PARTIDOS, {})


def provincia_de(partido: str, provincias: list[str]) -> str:
    """La provincia de un partido de la plantilla, deducida (se corrige a mano)."""
    cod = codigo(partido)
    por_nombre = {_normalizar(p.split(" - ", 1)[-1]): p for p in provincias}
    if cod in PROVINCIA_DE_PARTIDO:
        return por_nombre.get(PROVINCIA_DE_PARTIDO[cod], "")
    if "sin asignar" in _normalizar(partido) and cod.isdigit():
        # "00006 - Sin Asignar" -> la provincia con código 6 ("6 - Córdoba", "00021 - Santa Fé").
        return next((p for p in provincias if codigo(p).isdigit() and int(codigo(p)) == int(cod)), "")
    return por_nombre.get("buenos aires", "")


def guardar_partido(id_partido: str, partido: str, provincia: str) -> None:
    with _lock:
        datos = partidos()
        datos[str(id_partido).strip()] = {"partido": partido.strip(), "provincia": provincia.strip()}
        _guardar(PARTIDOS, datos)


def ubicacion(valor_localidad: str) -> tuple[str, str]:
    """(partido, provincia) de una localidad, como los pide la plantilla
    ("00031 - ALBERTI", "B - Buenos Aires"), o vacíos si no se puede saber."""
    loc = localidad(valor_localidad)
    if not loc:
        return "", ""
    dato = partidos().get(loc["id_partido"], {})
    return dato.get("partido", ""), dato.get("provincia", "")


# ---------------------------------------------------------------------------
# Listas de la plantilla: agregados y quitados
# ---------------------------------------------------------------------------

def extras() -> dict[str, dict[str, list[str]]]:
    return _leer(EXTRAS, {})


def agregar(lista: str, valor: str) -> None:
    valor = valor.strip()
    if " - " not in valor:
        raise ErrorArchivo("Escribilo como en Albor: «código - nombre» (por ejemplo «PSA - Planta Alberti»)")
    with _lock:
        datos = extras()
        entrada = datos.setdefault(lista, {"agregados": [], "quitados": []})
        if valor in entrada["quitados"]:
            entrada["quitados"].remove(valor)
        elif valor not in entrada["agregados"]:
            entrada["agregados"].append(valor)
        _guardar(EXTRAS, datos)


def quitar(lista: str, valor: str) -> None:
    with _lock:
        datos = extras()
        entrada = datos.setdefault(lista, {"agregados": [], "quitados": []})
        if valor in entrada["agregados"]:
            entrada["agregados"].remove(valor)
        elif valor not in entrada["quitados"]:
            entrada["quitados"].append(valor)
        _guardar(EXTRAS, datos)


def aplicar(listas: dict[str, list[str]]) -> dict[str, list[str]]:
    """Las listas de la plantilla con lo agregado y lo quitado a mano, y la de
    localidades reemplazada por el catálogo si está cargado."""
    resultado = {}
    cambios = extras()
    for clave, valores in listas.items():
        entrada = cambios.get(clave, {})
        quitados = set(entrada.get("quitados", []))
        resultado[clave] = [v for v in valores if v not in quitados] + [
            v for v in entrada.get("agregados", []) if v not in valores]
    catalogo = localidades()
    if catalogo:
        resultado["localidad"] = [texto_localidad(l) for l in catalogo]
    return resultado
