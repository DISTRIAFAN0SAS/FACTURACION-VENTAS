"""Sistema de facturación y ventas — Streamlit.
Ejecutar:  streamlit run app.py
"""
from datetime import date
from io import BytesIO

import pandas as pd
import streamlit as st

import db
from db import METODOS, ESTADOS_PROD, CATEGORIAS
from pdf import generar_pdf

st.set_page_config(page_title="Facturación y Ventas", page_icon="🧾", layout="wide")
db.init_db()
CFG = db.get_config()
IVA = float(CFG["iva_pct"])
PESOS = st.column_config.NumberColumn(format="$ %d")


def money(v):
    return "$ {:,.0f}".format(v or 0).replace(",", ".")


# ------------------------------------------------------------------ Resumen
def pagina_dashboard():
    st.title("📊 Resumen")
    docs = pd.DataFrame(db.listar_documentos())
    if docs.empty:
        st.info("Aún no hay documentos. Crea tu primera venta en **Cotizador**.")
        return
    docs["fecha"] = pd.to_datetime(docs["fecha"])
    fac = docs[(docs.tipo == "Factura") & (docs.estado != "Anulada")].copy()
    fac["saldo"] = fac.total - fac.pagado
    hoy = pd.Timestamp(date.today())
    mes = fac[(fac.fecha.dt.year == hoy.year) & (fac.fecha.dt.month == hoy.month)]

    c = st.columns(5)
    c[0].metric("Ventas del mes", money(mes.total.sum()))
    c[1].metric("Órdenes del mes", len(mes))
    c[2].metric("Cobrado (total)", money(fac.pagado.sum()))
    c[3].metric("Por cobrar", money(fac.saldo.sum()))
    c[4].metric("En producción / envío", int(fac.estado_prod.isin(["Producción", "Envío"]).sum()))

    col1, col2, col3 = st.columns(3)
    with col1:
        st.subheader("Ventas por mes")
        if not fac.empty:
            st.bar_chart(fac.groupby(fac.fecha.dt.to_period("M").astype(str)).total.sum())
    with col2:
        st.subheader("Ventas por categoría")
        items = pd.DataFrame(db.q(
            """SELECT i.categoria, i.total FROM items i JOIN documentos d ON d.id=i.documento_id
               WHERE d.tipo='Factura' AND d.estado!='Anulada'"""))
        if not items.empty:
            st.bar_chart(items.groupby("categoria").total.sum())
    with col3:
        st.subheader("Órdenes por estado")
        est = docs[docs.estado_prod.notna()].estado_prod.value_counts()
        if not est.empty:
            st.bar_chart(est)

    st.subheader("Órdenes con saldo pendiente")
    pend = fac[fac.saldo > 0][["orden", "numero", "fecha", "cliente", "telefono", "total", "pagado", "saldo", "estado_prod"]]
    if pend.empty:
        st.success("No hay cartera pendiente 🎉")
    else:
        st.dataframe(pend.assign(fecha=pend.fecha.dt.date), hide_index=True, width="stretch",
                     column_config={k: PESOS for k in ("total", "pagado", "saldo")})


# ------------------------------------------------------------------ Cotizador
CART_COLS = ["categoria", "descripcion", "unidad", "ancho", "alto", "cantidad", "precio"]
RESET_KEYS = ["cli_sel", "cli_nombre", "cli_tel", "ref", "abono", "m_abono", "r_abono", "saldo_pago",
              "m_saldo", "r_saldo", "estado_prod", "desc_pct", "lt_texto"]


def _carrito_vacio():
    return pd.DataFrame(columns=CART_COLS)


def _sync_cliente():
    sel = st.session_state.get("cli_sel")
    if sel:
        c = db.q("SELECT * FROM clientes WHERE id=?", (sel,))[0]
        st.session_state.cli_nombre = c["nombre"]
        st.session_state.cli_tel = c["telefono"] or ""


def _agregar(item):
    st.session_state.cart = pd.concat([st.session_state.cart, pd.DataFrame([item])], ignore_index=True)
    st.rerun()


def _bloque_pago(titulo, k_monto, k_met, k_rec, col_monto_key):
    """Fila: monto · método · efectivo recibido · vueltas. Devuelve (monto, método, recibido, vueltas)."""
    c = st.columns(4)
    monto = c[0].number_input(titulo, min_value=0.0, step=10000.0, key=k_monto)
    met = c[1].selectbox("Método", METODOS, key=k_met, label_visibility="visible")
    rec = vuelt = 0.0
    if met == "Efectivo" and monto > 0:
        rec = c[2].number_input("Efectivo recibido (vueltas)", min_value=0.0, step=10000.0, key=k_rec,
                                help="Déjalo en 0 si pagó exacto.")
        vuelt = max(rec - monto, 0)
        if rec:
            c[3].metric("Vueltas", money(vuelt))
    return monto, met, rec, vuelt


def pagina_cotizador():
    st.title("🧾 Cotizador")
    if st.session_state.pop("_reset_cot", False):
        for k in RESET_KEYS:
            st.session_state.pop(k, None)
        st.session_state.cart = _carrito_vacio()
    if "cart" not in st.session_state:
        st.session_state.cart = _carrito_vacio()
    if msg := st.session_state.pop("_ok", None):
        st.success(msg)

    cat = pd.DataFrame(db.q("SELECT * FROM catalogo WHERE activo=1 ORDER BY categoria, nombre, descripcion"))
    if cat.empty:
        st.warning("El catálogo está vacío. Impórtalo en la sección **Catálogo**.")
        return

    # --- Encabezado: tipo, fecha, orden, cliente
    h = st.columns([1.2, 1, 1])
    tipo = h[0].radio("Documento", ["Factura", "Cotización"], horizontal=True,
                      format_func=lambda x: "Factura / Orden" if x == "Factura" else "Cotización")
    fecha = h[1].date_input("Fecha", date.today())
    h[2].text_input("# de orden", db.siguiente_orden(fecha), disabled=True,
                    help="Fecha (AAAAMMDD) + consecutivo del día. Se asigna al guardar.")

    clientes = db.q("SELECT * FROM clientes ORDER BY nombre")
    opciones = {c["id"]: f"{c['nombre']} · {c['telefono'] or 's/tel'}" for c in clientes}
    k = st.columns([1.4, 1.4, 1])
    k[2].selectbox("Buscar cliente existente", list(opciones), format_func=opciones.get, index=None,
                   key="cli_sel", on_change=_sync_cliente, placeholder="(opcional)")
    nombre = k[0].text_input("Nombre del cliente *", key="cli_nombre")
    tel = k[1].text_input("Teléfono del cliente", key="cli_tel")
    ref = st.text_area("Referencia (notas / descripción del trabajo)", key="ref", height=80)

    # --- a. Agregar producto
    st.markdown("#### a) Agregar producto")
    a, b = st.columns([1, 3])
    categoria = a.selectbox("Categoría", [c for c in CATEGORIAS if c in set(cat.categoria)] or sorted(cat.categoria.unique()))
    sub = cat[cat.categoria == categoria]
    nueva = None

    if categoria == "Letreros":
        modo = b.radio("Tipo", ["Letrero (valor por cm de altura)", "Soporte en Alucobond"], horizontal=True)
        if modo.startswith("Letrero"):
            letr = sub[sub.unidad.str.upper() == "CM"]
            if letr.empty:
                st.warning("No hay materiales de letreros en el catálogo.")
            else:
                f = st.columns([2, 2, 1])
                texto = f[0].text_input("Descripción (texto / figura)", key="lt_texto")
                material = f[1].selectbox("Material", list(dict.fromkeys(letr.nombre)))
                luz = f[2].radio("¿Luz?", ["Sin luz", "Con luz"], horizontal=True)
                fila = letr[(letr.nombre == material) & (letr.descripcion.str.lower() == luz.lower())]
                vcm = float(fila.precio.iloc[0]) if not fila.empty else 0.0
                g = st.columns(3)
                altura = g[0].number_input("Altura más alta (cm)", min_value=0.0, value=10.0, step=1.0)
                cant = g[1].number_input("Cantidad", min_value=1.0, value=1.0, step=1.0)
                precio = g[2].number_input("Valor por cm", min_value=0.0, value=vcm, step=100.0)
                unit = altura * precio
                st.caption(f"Valor unitario: **{money(unit)}** (altura × valor por cm) · Total: **{money(unit * cant)}**")
                nueva = dict(categoria=categoria, descripcion=f"{texto or 'Letrero'} — {material} {luz.lower()}",
                             unidad="CM", ancho=None, alto=altura, cantidad=cant, precio=precio)
        else:
            sop = sub[sub.unidad.str.upper() == "M2"]
            pm2 = float(sop.precio.iloc[0]) if not sop.empty else 0.0
            f = st.columns(3)
            a_cm = f[0].number_input("Ancho (cm)", min_value=0.0, value=100.0, step=1.0)
            h_cm = f[1].number_input("Alto (cm)", min_value=0.0, value=50.0, step=1.0)
            precio = f[2].number_input("Precio m² Alucobond", min_value=0.0, value=pm2, step=1000.0)
            area = a_cm * h_cm / 10000
            st.caption(f"Área: **{area:.2f} m²** × {money(precio)} = **{money(area * precio)}**")
            nueva = dict(categoria=categoria, descripcion=f"Soporte en Alucobond ({a_cm:g} x {h_cm:g} cm)",
                         unidad="M2", ancho=a_cm / 100, alto=h_cm / 100, cantidad=1.0, precio=precio)
    else:
        etiquetas = {
            r.id: f"{r.nombre} — {r.descripcion}" + (f" [{r.unidad}]" if r.unidad != "M2" else "")
            + (f"  ·  {money(r.precio)}" if r.precio else "  ·  POR COTIZAR")
            for r in sub.itertuples()
        }
        pid = b.selectbox("Producto (escribe para buscar)", list(etiquetas), format_func=etiquetas.get)
        p = sub[sub.id == pid].iloc[0]
        es_m2 = p.unidad.upper() == "M2"
        f = st.columns(4)
        ancho = alto = None
        if es_m2:
            ancho = f[0].number_input("Ancho (m)", min_value=0.0, value=1.0, step=0.1, format="%.2f")
            alto = f[1].number_input("Alto (m)", min_value=0.0, value=1.0, step=0.1, format="%.2f")
            cant = f[2].number_input("Piezas", min_value=1.0, value=1.0, step=1.0)
        else:
            cant = f[0].number_input("Cantidad", min_value=1.0, value=1.0, step=1.0)
        precio = f[3].number_input("Valor unitario (sin IVA)", min_value=0.0, value=float(p.precio), step=1000.0)
        if es_m2:
            tot = db.total_linea(dict(unidad="M2", ancho=ancho, alto=alto, cantidad=cant, precio=precio))
            st.caption(f"Área total: **{ancho * alto * cant:.2f} m²** × {money(precio)} = **{money(tot)}**")
        nueva = dict(categoria=p.categoria, descripcion=f"{p.nombre} - {p.descripcion}".strip(" -"),
                     unidad=p.unidad, ancho=ancho, alto=alto, cantidad=cant, precio=precio)

    if nueva and st.button("➕ Agregar a la orden", type="primary"):
        _agregar(nueva)

    # --- Detalle
    st.markdown("#### Detalle")
    if st.session_state.cart.empty:
        st.info("Agrega al menos un producto.")
        return

    edit = st.data_editor(
        st.session_state.cart, num_rows="dynamic", width="stretch", hide_index=True,
        column_order=["descripcion", "ancho", "alto", "cantidad", "unidad", "precio"],
        column_config={
            "descripcion": st.column_config.TextColumn("Descripción", width="large"),
            "ancho": st.column_config.NumberColumn("Ancho (m)", format="%.2f"),
            "alto": st.column_config.NumberColumn("Alto (m) / Altura (cm)", format="%.2f"),
            "cantidad": st.column_config.NumberColumn("Cant./Piezas"),
            "unidad": st.column_config.TextColumn("Und.", disabled=True),
            "precio": st.column_config.NumberColumn("Valor unit. / por cm", format="$ %d"),
        },
        key="cart_editor",
    )
    items = [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in edit.to_dict("records")]
    items = [i for i in items if i.get("descripcion")]
    for i in items:
        i["total"] = db.total_linea(i)

    c1, c2 = st.columns([1, 1])
    desc_pct = c1.number_input("Descuento %", 0.0, 100.0, 0.0, step=1.0, key="desc_pct")
    aplica_iva = c2.checkbox(f"Aplicar IVA ({IVA:g}%)", value=True)

    t = db.calcular(items, desc_pct, aplica_iva, IVA)
    st.dataframe(
        pd.DataFrame([{"Producto": i["descripcion"], "Valor (sin IVA)": i["total"],
                       "Valor con IVA": round(i["total"] * (1 + IVA / 100)) if aplica_iva else i["total"]}
                      for i in items]),
        hide_index=True, width="stretch",
        column_config={"Valor (sin IVA)": PESOS, "Valor con IVA": PESOS})
    m = st.columns(5)
    m[0].metric("b) Valor (subtotal)", money(t["subtotal"]))
    m[1].metric("Descuento", money(t["descuento"]))
    m[2].metric("IVA", money(t["iva"]))
    m[3].metric("c) Valor con IVA (TOTAL)", money(t["total"]))

    # --- Pagos y estado (solo factura / orden)
    abono = saldo = 0.0
    m_ab = m_sa = METODOS[1]
    rec_ab = rec_sa = 0.0
    estado = None
    if tipo == "Factura":
        st.markdown("#### Pagos y estado")
        abono, m_ab, rec_ab, _ = _bloque_pago("Pago abono", "abono", "m_abono", "r_abono", None)
        saldo, m_sa, rec_sa, _ = _bloque_pago("Pago saldo", "saldo_pago", "m_saldo", "r_saldo", None)
        pendiente = t["total"] - abono - saldo
        e = st.columns([1, 1, 2])
        e[0].metric("Saldo pendiente", money(pendiente))
        estado = e[1].selectbox("Estado", ESTADOS_PROD, key="estado_prod")
    else:
        st.caption("Las cotizaciones no llevan pagos ni estado. Al convertirla en factura se activan.")

    if st.button(f"💾 Guardar {'orden' if tipo == 'Factura' else 'cotización'}", type="primary"):
        if not nombre.strip():
            st.error("Escribe el nombre del cliente.")
        elif not items:
            st.error("No hay productos.")
        elif abono + saldo > t["total"]:
            st.error("Abono + saldo superan el total.")
        else:
            cid = db.obtener_o_crear_cliente(nombre, tel)
            did, numero = db.guardar_documento(tipo, cid, items, desc_pct, aplica_iva, IVA, ref, fecha,
                                               estado_prod=estado)
            if abono > 0:
                db.registrar_pago(did, abono, m_ab, fecha, "Abono", rec_ab)
            if saldo > 0:
                db.registrar_pago(did, saldo, m_sa, fecha, "Saldo", rec_sa)
            st.session_state._reset_cot = True
            st.session_state._ultimo = did
            orden = db.documento(did)["orden"]
            st.session_state._ok = f"{tipo} **{numero}** guardada · Orden **{orden}**."
            st.rerun()

    if st.button("🗑️ Vaciar formulario"):
        st.session_state._reset_cot = True
        st.rerun()


def _descarga_ultimo():
    if "_ultimo" in st.session_state:
        d = db.documento(st.session_state._ultimo)
        st.download_button(f"⬇️ PDF de {d['numero']}", generar_pdf(d, CFG), f"{d['numero']}.pdf", "application/pdf")


# ------------------------------------------------------------------ Documentos
def pagina_documentos():
    st.title("📁 Documentos")
    docs = pd.DataFrame(db.listar_documentos())
    if docs.empty:
        st.info("Sin documentos todavía.")
        return
    docs["saldo"] = docs.total - docs.pagado
    docs["estado_pago"] = [db.estado_pago(r) for r in docs.to_dict("records")]
    f = st.columns(6)
    tipo = f[0].selectbox("Tipo", ["Todos", "Factura", "Cotización"])
    est = f[1].selectbox("Pago", ["Todos"] + sorted(docs.estado_pago.unique()))
    prod = f[2].selectbox("Producción", ["Todos"] + ESTADOS_PROD)
    cli = f[3].text_input("Cliente / tel.")
    num = f[4].text_input("Orden / número")
    rango = f[5].date_input("Rango de fechas", [], help="Opcional")
    v = docs
    if tipo != "Todos":
        v = v[v.tipo == tipo]
    if est != "Todos":
        v = v[v.estado_pago == est]
    if prod != "Todos":
        v = v[v.estado_prod == prod]
    if cli:
        v = v[(v.cliente.fillna("").str.contains(cli, case=False)) | (v.telefono.fillna("").str.contains(cli))]
    if num:
        v = v[(v.numero.str.contains(num, case=False)) | (v.orden.fillna("").str.contains(num))]
    if len(rango) == 2:
        v = v[(v.fecha >= str(rango[0])) & (v.fecha <= str(rango[1]))]
    st.dataframe(v[["orden", "numero", "tipo", "fecha", "cliente", "telefono", "total", "pagado", "saldo",
                    "estado_pago", "estado_prod"]],
                 hide_index=True, width="stretch", column_config={k: PESOS for k in ("total", "pagado", "saldo")})

    if v.empty:
        return
    sel = st.selectbox("Abrir documento", v.id.tolist(),
                       format_func=lambda i: f"{v[v.id == i].numero.iloc[0]} · {v[v.id == i].orden.iloc[0]} — {v[v.id == i].cliente.iloc[0]}")
    d = db.documento(sel)
    st.divider()
    st.subheader(f"{d['tipo']} {d['numero']}  ·  Orden {d['orden']}  ·  {db.estado_pago(d)}")
    st.write(f"**Cliente:** {d['cliente']}  |  **Tel:** {d['cliente_tel'] or '-'}  |  **Fecha:** {d['fecha']}")
    if d["notas"]:
        st.write(f"**Referencia:** {d['notas']}")
    st.dataframe(pd.DataFrame(d["items"])[["descripcion", "ancho", "alto", "cantidad", "unidad", "precio", "total"]],
                 hide_index=True, width="stretch", column_config={"precio": PESOS, "total": PESOS})
    m = st.columns(4)
    m[0].metric("Valor (subtotal)", money(d["subtotal"]))
    m[1].metric("IVA", money(d["iva"]))
    m[2].metric("Valor con IVA (total)", money(d["total"]))
    m[3].metric("Saldo", money(d["saldo"]) if d["tipo"] == "Factura" else "—")

    acc = st.columns(4)
    acc[0].download_button("⬇️ PDF", generar_pdf(d, CFG), f"{d['numero']}.pdf", "application/pdf")
    if d["estado"] != "Anulada":
        if d["tipo"] == "Cotización" and d["estado"] == "Vigente":
            if acc[1].button("➡️ Convertir en factura"):
                _, n = db.convertir_cotizacion(sel)
                st.success(f"Factura {n} creada.")
                st.rerun()
        if acc[2].button("🚫 Anular"):
            db.anular(sel)
            st.rerun()

    if d["tipo"] == "Factura":
        e = st.columns([1, 1, 3])
        actual = d["estado_prod"] or ESTADOS_PROD[0]
        nuevo = e[0].selectbox("Estado de la orden", ESTADOS_PROD, index=ESTADOS_PROD.index(actual), key=f"ep{sel}")
        if e[1].button("Actualizar estado") and nuevo != actual:
            db.cambiar_estado_prod(sel, nuevo)
            st.rerun()

    if d["tipo"] == "Factura" and d["estado"] != "Anulada":
        st.markdown("##### Abonos y pagos")
        if d["pagos"]:
            pg = pd.DataFrame(d["pagos"])
            for col in ("tipo", "recibido", "vueltas"):
                if col not in pg:
                    pg[col] = None
            st.dataframe(pg[["fecha", "tipo", "metodo", "monto", "recibido", "vueltas"]], hide_index=True,
                         column_config={"monto": PESOS, "recibido": PESOS, "vueltas": PESOS})
        if d["saldo"] > 0:
            p = st.columns(5)
            monto = p[0].number_input("Monto", 0.0, float(d["saldo"]), float(d["saldo"]), step=10000.0, key=f"pm{sel}")
            met = p[1].selectbox("Método", METODOS, key=f"pmet{sel}")
            rec = p[2].number_input("Efectivo recibido", 0.0, step=10000.0, key=f"prec{sel}",
                                    disabled=met != "Efectivo", help="Para calcular vueltas")
            fch = p[3].date_input("Fecha pago", date.today(), key=f"pf{sel}")
            if met == "Efectivo" and rec > monto:
                p[4].metric("Vueltas", money(rec - monto))
            if st.button("Registrar pago", type="primary"):
                if monto > 0:
                    db.registrar_pago(sel, monto, met, fch, recibido=rec if met == "Efectivo" else 0)
                    st.rerun()


# ------------------------------------------------------------------ Clientes
def pagina_clientes():
    st.title("👥 Clientes")
    with st.expander("➕ Nuevo cliente", expanded=not db.q("SELECT 1 FROM clientes LIMIT 1")):
        with st.form("nuevo_cli", clear_on_submit=True):
            c = st.columns(2)
            nombre = c[0].text_input("Nombre / Razón social *")
            doc = c[1].text_input("NIT / CC")
            tel = c[0].text_input("Teléfono")
            mail = c[1].text_input("Email")
            dire = st.text_input("Dirección")
            if st.form_submit_button("Guardar", type="primary"):
                if nombre.strip():
                    db.ex("INSERT INTO clientes (nombre,documento,telefono,email,direccion) VALUES (?,?,?,?,?)",
                          (nombre.strip(), doc, tel, mail, dire))
                    st.rerun()
                else:
                    st.error("El nombre es obligatorio.")
    df = pd.DataFrame(db.q("SELECT * FROM clientes ORDER BY nombre"))
    if df.empty:
        return
    st.caption("Los clientes también se crean solos desde el Cotizador (nombre + teléfono).")
    ed = st.data_editor(df, hide_index=True, width="stretch", disabled=["id"], num_rows="fixed", key="cli_ed")
    if st.button("💾 Guardar cambios de clientes"):
        for r in ed.to_dict("records"):
            db.ex("UPDATE clientes SET nombre=?,documento=?,telefono=?,email=?,direccion=? WHERE id=?",
                  (r["nombre"], r["documento"], r["telefono"], r["email"], r["direccion"], r["id"]))
        st.success("Cambios guardados.")


# ------------------------------------------------------------------ Catálogo
def pagina_catalogo():
    st.title("📚 Catálogo de productos")
    df = pd.DataFrame(db.q("SELECT * FROM catalogo ORDER BY categoria, nombre, descripcion"))
    cats = ["Todas"] + [c for c in CATEGORIAS if df.empty or c in set(df.categoria)]
    cf = st.radio("Categoría", cats, horizontal=True)
    v = df if cf == "Todas" or df.empty else df[df.categoria == cf]
    if cf == "Letreros":
        st.caption("Letreros: unidad **CM** = valor por cm de altura (una fila sin luz y otra con luz por material); "
                   "unidad **M2** = soporte Alucobond por m².")
    else:
        st.caption("Edita precios en la tabla. Fila vacía inferior = nuevo producto; selecciona fila + Supr = borrar. "
                   "Precios **sin IVA**; 'M2' se cobra por área.")
    ed = st.data_editor(
        v, hide_index=True, width="stretch", num_rows="dynamic", key=f"cat_ed_{cf}",
        column_config={
            "id": st.column_config.NumberColumn(disabled=True),
            "categoria": st.column_config.SelectboxColumn("Categoría", options=CATEGORIAS, required=True),
            "precio": PESOS,
            "activo": st.column_config.CheckboxColumn("Activo"),
        },
    )
    if st.button("💾 Guardar catálogo", type="primary"):
        ids_orig = set(v.id.tolist())
        ids_new = set()
        for r in ed.to_dict("records"):
            r = {k: (None if pd.isna(x) else x) for k, x in r.items()}
            if not r.get("nombre"):
                continue
            if r.get("id") is not None:
                ids_new.add(int(r["id"]))
                db.ex("UPDATE catalogo SET categoria=?,nombre=?,descripcion=?,unidad=?,precio=?,activo=? WHERE id=?",
                      (r["categoria"], r["nombre"], r["descripcion"], r["unidad"], r["precio"] or 0,
                       int(r["activo"] if r["activo"] is not None else 1), int(r["id"])))
            else:
                db.ex("INSERT INTO catalogo (categoria,nombre,descripcion,unidad,precio,activo) VALUES (?,?,?,?,?,?)",
                      (r["categoria"] or (cf if cf != "Todas" else "Insumos"), r["nombre"], r["descripcion"],
                       r["unidad"] or ("CM" if cf == "Letreros" else "UNIDAD"), r["precio"] or 0, 1))
        for i in ids_orig - ids_new:
            db.ex("DELETE FROM catalogo WHERE id=?", (i,))
        st.success("Catálogo actualizado.")
        st.rerun()

    with st.expander("📥 Reimportar desde Excel"):
        st.write("Sube tu **lista de precios** (4 bloques) o el **cotizador de letreros** (hoja 'Precios'); "
                 "se detecta el formato solo.")
        up = st.file_uploader("Archivo .xlsx", type="xlsx")
        rep = st.checkbox("Reemplazar las categorías que trae el archivo", value=False)
        if up and st.button("Importar"):
            n = db.importar_excel(up, reemplazar=rep)
            st.success(f"{n} productos importados.")
            st.rerun()


# ------------------------------------------------------------------ Reportes
def pagina_reportes():
    st.title("📈 Reportes")
    c = st.columns(2)
    desde = c[0].date_input("Desde", date.today().replace(day=1))
    hasta = c[1].date_input("Hasta", date.today())
    rng = (str(desde), str(hasta))
    df = pd.DataFrame(db.q(
        """SELECT d.orden, d.numero, d.fecha, c.nombre cliente, c.telefono, d.subtotal, d.descuento, d.iva,
                  d.total, d.estado_prod estado,
                  COALESCE((SELECT SUM(monto) FROM pagos p WHERE p.documento_id=d.id),0) pagado
           FROM documentos d LEFT JOIN clientes c ON c.id=d.cliente_id
           WHERE d.tipo='Factura' AND d.estado!='Anulada' AND d.fecha BETWEEN ? AND ?
           ORDER BY d.fecha, d.orden""", rng))
    if df.empty:
        st.info("Sin facturas en el rango.")
        return
    df["saldo"] = df.total - df.pagado
    m = st.columns(4)
    m[0].metric("Facturado", money(df.total.sum()))
    m[1].metric("IVA generado", money(df.iva.sum()))
    m[2].metric("Cobrado", money(df.pagado.sum()))
    m[3].metric("Por cobrar", money(df.saldo.sum()))
    fmt = {k: PESOS for k in ("subtotal", "descuento", "iva", "total", "pagado", "saldo")}
    st.subheader("Órdenes / facturas")
    st.dataframe(df, hide_index=True, width="stretch", column_config=fmt)

    pg = pd.DataFrame(db.q(
        """SELECT p.fecha, d.orden, d.numero, p.tipo, p.metodo, p.monto, p.vueltas
           FROM pagos p JOIN documentos d ON d.id=p.documento_id
           WHERE d.estado!='Anulada' AND p.fecha BETWEEN ? AND ? ORDER BY p.fecha, p.id""", rng))
    st.subheader("Cobros por método de pago")
    if pg.empty:
        met = pd.DataFrame(columns=["metodo", "monto", "pagos"])
        st.caption("Sin pagos en el rango.")
    else:
        met = pg.groupby("metodo").agg(monto=("monto", "sum"), pagos=("monto", "count")).reset_index()
        st.dataframe(met, hide_index=True, width="stretch", column_config={"monto": PESOS})
        with st.expander("Detalle de pagos"):
            st.dataframe(pg, hide_index=True, width="stretch", column_config={"monto": PESOS, "vueltas": PESOS})

    prod = pd.DataFrame(db.q(
        """SELECT i.categoria, i.descripcion producto, SUM(i.cantidad) cantidad, SUM(i.total) total
           FROM items i JOIN documentos d ON d.id=i.documento_id
           WHERE d.tipo='Factura' AND d.estado!='Anulada' AND d.fecha BETWEEN ? AND ?
           GROUP BY i.categoria, i.descripcion ORDER BY total DESC""", rng))
    st.subheader("Productos más vendidos")
    st.dataframe(prod, hide_index=True, width="stretch", column_config={"total": PESOS})
    cli = df.groupby("cliente")[["total", "saldo"]].sum().sort_values("total", ascending=False).reset_index()
    st.subheader("Ventas por cliente")
    st.dataframe(cli, hide_index=True, width="stretch", column_config={k: PESOS for k in ("total", "saldo")})

    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, sheet_name="Ordenes", index=False)
        pg.to_excel(w, sheet_name="Pagos", index=False)
        met.to_excel(w, sheet_name="Por metodo", index=False)
        prod.to_excel(w, sheet_name="Productos", index=False)
        cli.to_excel(w, sheet_name="Clientes", index=False)
    st.download_button("⬇️ Exportar a Excel", buf.getvalue(), f"reporte_{desde}_{hasta}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ------------------------------------------------------------------ Configuración
def pagina_config():
    st.title("⚙️ Configuración")
    with st.form("cfg"):
        emp = st.text_input("Nombre de la empresa", CFG["empresa"])
        c = st.columns(3)
        nit = c[0].text_input("NIT", CFG["nit"])
        tel = c[1].text_input("Teléfono", CFG["telefono"])
        iva = c[2].number_input("IVA %", 0.0, 100.0, float(CFG["iva_pct"]))
        dire = st.text_input("Dirección", CFG["direccion"])
        if st.form_submit_button("Guardar", type="primary"):
            db.set_config(dict(empresa=emp, nit=nit, telefono=tel, iva_pct=iva, direccion=dire))
            st.success("Guardado.")
            st.rerun()
    st.caption("Nota: esto es un sistema de gestión interna. No reemplaza la facturación electrónica ante la DIAN.")


PAGINAS = {
    "📊 Resumen": pagina_dashboard,
    "🧾 Cotizador": pagina_cotizador,
    "📁 Documentos": pagina_documentos,
    "👥 Clientes": pagina_clientes,
    "📚 Catálogo": pagina_catalogo,
    "📈 Reportes": pagina_reportes,
    "⚙️ Configuración": pagina_config,
}
st.sidebar.title(CFG["empresa"])
sel = st.sidebar.radio("Menú", list(PAGINAS), label_visibility="collapsed")
PAGINAS[sel]()
if sel == "🧾 Cotizador":
    _descarga_ultimo()
