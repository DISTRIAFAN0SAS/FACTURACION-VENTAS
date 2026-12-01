"""Capa de datos (SQLite) del sistema de facturación y ventas."""
import sqlite3
import warnings
from pathlib import Path
from datetime import date

import openpyxl

warnings.filterwarnings("ignore", message="Data Validation extension")

BASE = Path(__file__).parent
DB_PATH = BASE / "facturacion.db"
EXCEL_PATH = BASE / "lista_precios.xlsx"
LETREROS_PATH = BASE / "lista_letreros.xlsx"

METODOS = ["QR", "Efectivo", "Transferencia"]
ESTADOS_PROD = ["Producción", "Envío", "Entregado", "Finalizado y no recogido", "Cancelado"]
CATEGORIAS = ["Productos por M2", "Estructuras", "Insumos", "Litografía", "Letreros"]

# Cada bloque del Excel de lista de precios: (categoría, col nombre, descripción, medida/cantidad, precio)
BLOQUES = [
    ("Productos por M2", "B", "C", "D", "E"),
    ("Estructuras", "G", "H", "I", "J"),
    ("Insumos", "L", "M", "N", "O"),
    ("Litografía", "Q", "R", "S", "T"),
]


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def _col(c, tabla, col, ddl):
    cols = [r[1] for r in c.execute(f"PRAGMA table_info({tabla})")]
    if col not in cols:
        c.execute(f"ALTER TABLE {tabla} ADD COLUMN {col} {ddl}")


def init_db():
    with conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS config (clave TEXT PRIMARY KEY, valor TEXT);
            CREATE TABLE IF NOT EXISTS clientes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL, documento TEXT, telefono TEXT,
                email TEXT, direccion TEXT
            );
            CREATE TABLE IF NOT EXISTS catalogo (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                categoria TEXT NOT NULL, nombre TEXT NOT NULL,
                descripcion TEXT, unidad TEXT, precio REAL DEFAULT 0,
                activo INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS documentos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tipo TEXT NOT NULL,            -- Cotización | Factura
                numero TEXT NOT NULL UNIQUE,
                fecha TEXT NOT NULL,
                cliente_id INTEGER REFERENCES clientes(id),
                subtotal REAL, descuento REAL, iva REAL, total REAL,
                aplica_iva INTEGER DEFAULT 1,
                estado TEXT DEFAULT 'Vigente', -- Vigente | Convertida | Anulada
                notas TEXT, origen_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                documento_id INTEGER NOT NULL REFERENCES documentos(id) ON DELETE CASCADE,
                categoria TEXT, descripcion TEXT, unidad TEXT,
                ancho REAL, alto REAL, cantidad REAL,
                precio REAL, total REAL
            );
            CREATE TABLE IF NOT EXISTS pagos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                documento_id INTEGER NOT NULL REFERENCES documentos(id) ON DELETE CASCADE,
                fecha TEXT NOT NULL, monto REAL NOT NULL, metodo TEXT
            );
            """
        )
        # Migraciones (bases creadas con la versión anterior)
        _col(c, "documentos", "orden", "TEXT")
        _col(c, "documentos", "estado_prod", "TEXT")
        _col(c, "pagos", "tipo", "TEXT")
        _col(c, "pagos", "recibido", "REAL")
        _col(c, "pagos", "vueltas", "REAL DEFAULT 0")

        defaults = {"empresa": "Mi Empresa de Publicidad", "nit": "", "direccion": "",
                    "telefono": "", "iva_pct": "19"}
        for k, v in defaults.items():
            c.execute("INSERT OR IGNORE INTO config VALUES (?,?)", (k, v))
        if c.execute("SELECT COUNT(*) FROM catalogo").fetchone()[0] == 0 and EXCEL_PATH.exists():
            importar_excel(EXCEL_PATH, c)
        # Letreros: se siembra una sola vez
        sembrado = c.execute("SELECT valor FROM config WHERE clave='seed_letreros'").fetchone()
        if not sembrado and LETREROS_PATH.exists():
            if not c.execute("SELECT 1 FROM catalogo WHERE categoria='Letreros'").fetchone():
                importar_excel(LETREROS_PATH, c)
            c.execute("INSERT OR REPLACE INTO config VALUES ('seed_letreros','1')")


# ---------- Configuración ----------
def get_config():
    with conn() as c:
        return {r["clave"]: r["valor"] for r in c.execute("SELECT * FROM config")}


def set_config(d: dict):
    with conn() as c:
        for k, v in d.items():
            c.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (k, str(v)))


# ---------- Importación de Excel ----------
def _txt(v):
    if v is None:
        return ""
    return " ".join(str(v).split())


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def leer_lista_precios(ws):
    """Hoja con 4 bloques de columnas: M2, Estructuras, Insumos, Litografía."""
    filas = []
    for cat, cn, cd, cm, cp in BLOQUES:
        for r in range(4, ws.max_row + 1):  # fila 3 = encabezados
            nombre = _txt(ws[f"{cn}{r}"].value)
            if not nombre:
                continue
            desc = _txt(ws[f"{cd}{r}"].value)
            medida = _txt(ws[f"{cm}{r}"].value)
            precio = _num(ws[f"{cp}{r}"].value) or 0.0  # vacío = "por cotizar"
            if cat == "Productos por M2":
                unidad = "M2"
                if medida.upper() not in ("M2", ""):
                    desc = f"{desc} ({medida})".strip()
            else:
                unidad = medida or "UNIDAD"
            filas.append(dict(categoria=cat, nombre=nombre, descripcion=desc, unidad=unidad, precio=precio))
    return filas


def leer_letreros(ws):
    """Hoja 'Precios': material | $/cm sin luz | $/cm con luz  (filas 5-14) y soporte Alucobond ($/m²)."""
    filas = []
    for r in range(5, 15):
        mat = _txt(ws[f"A{r}"].value)
        if not mat:
            continue
        for col, luz in (("B", "Sin luz"), ("C", "Con luz")):
            p = _num(ws[f"{col}{r}"].value)
            if p is not None:
                filas.append(dict(categoria="Letreros", nombre=mat, descripcion=luz, unidad="CM", precio=p))
    for r in range(15, ws.max_row + 1):
        etq = _txt(ws[f"A{r}"].value)
        p = _num(ws[f"B{r}"].value)
        if etq and p is not None:
            nombre = "Soporte " + etq.split("(")[0].strip()
            filas.append(dict(categoria="Letreros", nombre=nombre, descripcion="Precio por m²", unidad="M2", precio=p))
    return filas


def leer_excel(fuente):
    wb = openpyxl.load_workbook(fuente, data_only=True)
    if "Precios" in wb.sheetnames:  # formato "Cotizador de letreros"
        return leer_letreros(wb["Precios"])
    return leer_lista_precios(wb.worksheets[0])


def importar_excel(fuente, c=None, reemplazar=False):
    filas = leer_excel(fuente)
    own = c is None
    c = c or conn()
    if reemplazar and filas:  # solo reemplaza las categorías que trae el archivo
        cats = sorted({f["categoria"] for f in filas})
        c.execute(f"DELETE FROM catalogo WHERE categoria IN ({','.join('?' * len(cats))})", cats)
    c.executemany(
        "INSERT INTO catalogo (categoria,nombre,descripcion,unidad,precio) VALUES (:categoria,:nombre,:descripcion,:unidad,:precio)",
        filas,
    )
    if own:
        c.commit()
        c.close()
    return len(filas)


# ---------- Consultas genéricas ----------
def q(sql, params=()):
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params)]


def ex(sql, params=()):
    with conn() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


# ---------- Clientes ----------
def obtener_o_crear_cliente(nombre, telefono=""):
    nombre = (nombre or "").strip()
    telefono = (telefono or "").strip()
    r = q("SELECT id, telefono FROM clientes WHERE LOWER(nombre)=LOWER(?) ORDER BY id LIMIT 1", (nombre,))
    if r:
        if telefono and telefono != (r[0]["telefono"] or ""):
            ex("UPDATE clientes SET telefono=? WHERE id=?", (telefono, r[0]["id"]))
        return r[0]["id"]
    return ex("INSERT INTO clientes (nombre, telefono) VALUES (?,?)", (nombre, telefono))


# ---------- Documentos ----------
PREFIJO = {"Factura": "FAC", "Cotización": "COT"}


def siguiente_numero(tipo):
    p = PREFIJO[tipo]
    with conn() as c:
        r = c.execute("SELECT numero FROM documentos WHERE tipo=? ORDER BY id DESC LIMIT 1", (tipo,)).fetchone()
    n = int(r["numero"].split("-")[1]) + 1 if r else 1
    return f"{p}-{n:04d}"


def siguiente_orden(fecha=None):
    """Número de orden = fecha (AAAAMMDD) + consecutivo del día. Ej: 20261130-03"""
    pref = str(fecha or date.today()).replace("-", "")
    filas = q("SELECT DISTINCT orden FROM documentos WHERE orden LIKE ?", (pref + "-%",))
    n = max([int(r["orden"].split("-")[1]) for r in filas] or [0]) + 1
    return f"{pref}-{n:02d}"


def total_linea(it):
    """M2: ancho(m) x alto(m) x cantidad x precio · CM: altura(cm) x cantidad x valor por cm · resto: cant x precio."""
    cant = float(it.get("cantidad") or 0)
    precio = float(it.get("precio") or 0)
    und = (it.get("unidad") or "").strip().upper()
    ancho = float(it.get("ancho") or 0)
    alto = float(it.get("alto") or 0)
    if und == "M2":
        return round(ancho * alto * cant * precio) if ancho and alto else round(cant * precio)
    if und == "CM":
        return round(alto * cant * precio)
    return round(cant * precio)


def calcular(items, descuento_pct, aplica_iva, iva_pct):
    sub = sum(total_linea(i) for i in items)
    desc = round(sub * descuento_pct / 100)
    base = sub - desc
    iva = round(base * iva_pct / 100) if aplica_iva else 0
    return dict(subtotal=sub, descuento=desc, iva=iva, total=base + iva)


def guardar_documento(tipo, cliente_id, items, descuento_pct, aplica_iva, iva_pct, notas="",
                      fecha=None, origen_id=None, estado_prod=None, orden=None):
    t = calcular(items, descuento_pct, aplica_iva, iva_pct)
    numero = siguiente_numero(tipo)
    fecha = str(fecha or date.today())
    orden = orden or siguiente_orden(fecha)
    if tipo == "Factura" and not estado_prod:
        estado_prod = ESTADOS_PROD[0]
    with conn() as c:
        cur = c.execute(
            """INSERT INTO documentos (tipo,numero,fecha,cliente_id,subtotal,descuento,iva,total,
               aplica_iva,notas,origen_id,orden,estado_prod) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (tipo, numero, fecha, cliente_id, t["subtotal"], t["descuento"], t["iva"], t["total"],
             int(aplica_iva), notas, origen_id, orden, estado_prod),
        )
        did = cur.lastrowid
        for i in items:
            c.execute(
                """INSERT INTO items (documento_id,categoria,descripcion,unidad,ancho,alto,cantidad,precio,total)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (did, i.get("categoria"), i["descripcion"], i.get("unidad"), i.get("ancho"),
                 i.get("alto"), i.get("cantidad"), i.get("precio"), total_linea(i)),
            )
    return did, numero


def documento(did):
    d = q(
        """SELECT d.*, c.nombre cliente, c.documento cliente_doc, c.telefono cliente_tel,
                  c.email cliente_email, c.direccion cliente_dir
           FROM documentos d LEFT JOIN clientes c ON c.id=d.cliente_id WHERE d.id=?""",
        (did,),
    )[0]
    d["items"] = q("SELECT * FROM items WHERE documento_id=? ORDER BY id", (did,))
    d["pagos"] = q("SELECT * FROM pagos WHERE documento_id=? ORDER BY fecha,id", (did,))
    d["pagado"] = sum(p["monto"] for p in d["pagos"])
    d["saldo"] = d["total"] - d["pagado"]
    return d


def estado_pago(d):
    if d["estado"] == "Anulada":
        return "Anulada"
    if d["tipo"] == "Cotización":
        return d["estado"]
    if d["saldo"] <= 0:
        return "Pagada"
    return "Abonada" if d["pagado"] > 0 else "Pendiente"


def listar_documentos():
    return q(
        """SELECT d.id, d.tipo, d.numero, d.orden, d.fecha, c.nombre cliente, c.telefono telefono,
                  d.total, d.estado, d.estado_prod,
                  COALESCE((SELECT SUM(monto) FROM pagos p WHERE p.documento_id=d.id),0) pagado
           FROM documentos d LEFT JOIN clientes c ON c.id=d.cliente_id ORDER BY d.id DESC"""
    )


def registrar_pago(did, monto, metodo, fecha=None, tipo=None, recibido=0):
    """tipo: 'Abono' | 'Saldo' (si no se indica: Saldo cuando cubre lo pendiente). Vueltas solo en efectivo."""
    if tipo is None:
        tipo = "Saldo" if monto >= documento(did)["saldo"] else "Abono"
    vueltas = max((recibido or 0) - monto, 0) if metodo == "Efectivo" and recibido else 0
    ex("INSERT INTO pagos (documento_id,fecha,monto,metodo,tipo,recibido,vueltas) VALUES (?,?,?,?,?,?,?)",
       (did, str(fecha or date.today()), monto, metodo, tipo, recibido or None, vueltas))


def anular(did):
    ex("UPDATE documentos SET estado='Anulada', estado_prod=CASE WHEN estado_prod IS NULL THEN NULL ELSE 'Cancelado' END WHERE id=?", (did,))


def cambiar_estado_prod(did, nuevo):
    if nuevo == "Cancelado":
        return anular(did)
    ex("UPDATE documentos SET estado_prod=?, estado=CASE WHEN estado='Anulada' THEN 'Vigente' ELSE estado END WHERE id=?",
       (nuevo, did))


def convertir_cotizacion(did):
    d = documento(did)
    cfg = get_config()
    items = [dict(i) for i in d["items"]]
    desc_pct = round(d["descuento"] / d["subtotal"] * 100, 4) if d["subtotal"] else 0
    nid, num = guardar_documento(
        "Factura", d["cliente_id"], items, desc_pct, bool(d["aplica_iva"]),
        float(cfg["iva_pct"]), d["notas"] or "", origen_id=did, orden=d.get("orden"),
    )
    ex("UPDATE documentos SET estado='Convertida' WHERE id=?", (did,))
    return nid, num
