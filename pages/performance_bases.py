"""
performance_bases.py — Carrera Signature
Indicadores a partir de bases anexadas (Salesforce + Sign & Drive) cruzadas com o estoque.

- Armazenamento: Google Sheets (gspread, mesma conta de serviço do relatorio.py).
- Dados pessoais NÃO são gravados: CPF/CNPJ vira um hash (só serve para comparar),
  e nome, e-mail e telefone não são guardados.
"""

import io
import re
import hashlib
import datetime
from datetime import date, timedelta, timezone

import pandas as pd
import streamlit as st


# ══════════════════════════════════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════════════════════════════════
AZUL     = "#213144"
DOURADO  = "#b57b3f"
DOURADO2 = "#dfc28a"
BORDA    = "#d4c4a8"
CINZA    = "#64748b"
VERDE    = "#16a34a"
VERMELHO = "#dc2626"

SHEET_ID_ESTOQUE = "1BpAtiXz4AEuQg4kVx8OFonohPlvbScdOgWPIZRxQnxo"
GID_ESTOQUE      = "461042346"

# Planilhas onde ficam as bases anexadas (compartilhar como Editor com a conta de serviço).
# Os IDs abaixo são os padrão; dá para trocar pelos Secrets SHEET_ID_SALESFORCE e SHEET_ID_SIGNDRIVE.
ABA_SF  = "base_salesforce"
ABA_SD  = "base_signdrive"
ABA_LOG = "log_uploads"

ID_PLAN_PADRAO = {
    ABA_SF: "1G9o5-NDCI-satkLTup0hf1Y76jlf2krlTvTAJs0ub-E",   # planilha "Salesforce"
    ABA_SD: "15CzT0Gr6yoxxHShbYXtYvYUuW4SDQMRmfHiMsOHf9Q8",   # planilha "LM SD"
}
CHAVE_SECRET = {ABA_SF: "SHEET_ID_SALESFORCE", ABA_SD: "SHEET_ID_SIGNDRIVE"}

COLS_SF = ["pedido", "pedido_valido", "doc_hash", "fase", "fornecedor", "proprietario",
           "data_assinatura", "periodo", "qtd_veiculos", "comissionamento", "origem_venda",
           "origem_lead", "utm_campaign", "utm_medium", "utm_source", "midia", "sistema_origem"]
COLS_SD = ["proposta", "pedido", "prefixo", "doc_hash", "produto", "status_final",
           "status_contrato", "data_proposta", "modelo", "prazo", "franquia",
           "mensalidade", "tipo_contratacao"]

MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]

CSS = f"""
<style>
.pb-kpis {{ display:grid; grid-template-columns:repeat(3,1fr); gap:14px; margin:6px 0 22px; }}
.pb-kpi {{ background:#fff; border:1px solid {BORDA}; border-radius:16px; padding:20px 16px 16px;
           text-align:center; position:relative; overflow:hidden;
           box-shadow:0 2px 12px rgba(33,49,68,.06); }}
.pb-kpi::before {{ content:""; position:absolute; top:0; left:0; right:0; height:3px;
                   background:linear-gradient(90deg,{DOURADO},{DOURADO2}); }}
.pb-kpi-ic  {{ font-size:22px; margin-bottom:6px; }}
.pb-kpi-val {{ font-size:34px; font-weight:900; color:{AZUL}; line-height:1.1; }}
.pb-kpi-lb  {{ font-size:11px; font-weight:700; color:{CINZA}; text-transform:uppercase;
               letter-spacing:.7px; margin-top:6px; }}
.pb-delta   {{ font-size:13px; font-weight:700; margin-top:10px; }}
.pb-delta span {{ color:{CINZA}; font-weight:500; }}
.pb-sec {{ font-size:14px; font-weight:800; color:{AZUL}; text-transform:uppercase; letter-spacing:.8px;
           border-left:4px solid {DOURADO}; padding-left:12px; margin:26px 0 12px; }}
.pb-nota {{ font-size:12px; color:{CINZA}; margin:-4px 0 12px; }}
.pb-funil {{ margin:4px 0 16px; }}
.pb-fl {{ display:grid; grid-template-columns:190px 1fr 190px; gap:12px; align-items:center; margin:7px 0; }}
.pb-fl-nm {{ font-size:13px; font-weight:700; color:{AZUL}; text-align:right; }}
.pb-fl-tr {{ background:#efe9df; border-radius:8px; height:30px; }}
.pb-fl-br {{ height:30px; border-radius:8px; color:#fff; font-weight:800; font-size:13px;
            display:flex; align-items:center; justify-content:flex-end; padding-right:10px; min-width:34px; box-sizing:border-box; }}
.pb-fl-cv {{ font-size:12px; color:{CINZA}; font-weight:600; }}
@media (max-width:900px) {{ .pb-kpis {{ grid-template-columns:1fr; }} .pb-fl {{ grid-template-columns:110px 1fr 100px; }} }}
</style>
"""


# ══════════════════════════════════════════════════════════════════════════════
# UTILITÁRIOS
# ══════════════════════════════════════════════════════════════════════════════
def _hoje() -> date:
    """Data de hoje no fuso de Brasília (o servidor roda em UTC)."""
    return datetime.datetime.now(timezone(timedelta(hours=-3))).date()


def _secret(chave, padrao=""):
    try:
        return st.secrets[chave]
    except Exception:
        return padrao


def _so_digitos(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    s = str(v).strip()
    if s.lower() in ("nan", "none", "nat"):
        return ""
    s = re.sub(r"\.0+$", "", s)          # "93683.0" -> "93683"
    return re.sub(r"\D", "", s)


def _pedido_num(v) -> str:
    return _so_digitos(v).lstrip("0")


def _pedido_valido(p: str) -> bool:
    """Pedido de verdade tem de 3 a 9 dígitos. Mais que isso costuma ser CPF/CNPJ digitado no campo."""
    return 3 <= len(p) <= 9


def _doc_norm(v) -> str:
    d = _so_digitos(v)
    if not d:
        return ""
    if len(d) <= 11:
        return d.zfill(11) if len(d) >= 9 else ""     # CPF que perdeu o zero à esquerda
    if len(d) <= 14:
        return d.zfill(14)                            # CNPJ
    return ""


def _hash_doc(v) -> str:
    d = _doc_norm(v)
    if not d:
        return ""
    sal = str(_secret("DOC_SALT", "carrera-signature"))
    return hashlib.sha256((sal + d).encode()).hexdigest()[:20]


def _datas(serie: pd.Series) -> pd.Series:
    """Converte para data aceitando dd/mm/aaaa e ISO (aaaa-mm-dd[Thh:mm:ss])."""
    s = serie.astype(str).str.strip()
    out = pd.to_datetime(s, format="%d/%m/%Y", errors="coerce")
    falta = out.isna()
    if falta.any():
        out.loc[falta] = pd.to_datetime(s[falta].str[:10], format="%Y-%m-%d", errors="coerce")
    falta = out.isna()
    if falta.any():
        out.loc[falta] = pd.to_datetime(s[falta], errors="coerce", dayfirst=True)
    return out


def _col(df: pd.DataFrame, *nomes) -> pd.Series:
    for n in nomes:
        if n in df.columns:
            return df[n]
    return pd.Series([""] * len(df), index=df.index, dtype=object)


def _txt(serie: pd.Series) -> pd.Series:
    return serie.fillna("").astype(str).str.strip().replace({"nan": "", "None": "", "NaT": ""})


def _rotulo_periodo(ini: date, fim: date) -> str:
    return f"{ini.day:02d}–{fim.day:02d}/{MESES[fim.month - 1]}"


# ══════════════════════════════════════════════════════════════════════════════
# NORMALIZAÇÃO DAS BASES ANEXADAS
# ══════════════════════════════════════════════════════════════════════════════
def processar_salesforce(df_raw: pd.DataFrame):
    """Retorna (df_normalizado | None, erros, avisos)."""
    df = df_raw.copy()
    df.columns = [str(c).strip() for c in df.columns]

    obrig = {
        "Nro do Pedido": ["Nro do Pedido"],
        "Data Assinatura Contrat": ["Data Assinatura Contrat", "Data Assinatura Contrato"],
        "Fase": ["Fase"],
    }
    faltam = [k for k, alts in obrig.items() if not any(a in df.columns for a in alts)]
    if faltam:
        return None, [f"Colunas obrigatórias ausentes: {', '.join(faltam)}"], []

    ped = _col(df, "Nro do Pedido").map(_pedido_num)
    dt = _datas(_col(df, "Data Assinatura Contrat", "Data Assinatura Contrato"))
    qtd = pd.to_numeric(_col(df, "Quantidade de veículos"), errors="coerce").fillna(1).clip(lower=1).astype(int)

    out = pd.DataFrame({
        "pedido":          ped,
        "pedido_valido":   ped.map(lambda p: "1" if _pedido_valido(p) else "0"),
        "doc_hash":        _col(df, "CPF_CNPJ").map(_hash_doc),
        "fase":            _txt(_col(df, "Fase")),
        "fornecedor":      _txt(_col(df, "Fornecedor")),
        "proprietario":    _txt(_col(df, "Proprietário da oportunidade")),
        "data_assinatura": dt.dt.strftime("%Y-%m-%d").fillna(""),
        "periodo":         _txt(_col(df, "Período de contrato")).str.replace(r"\.0+$", "", regex=True),
        "qtd_veiculos":    qtd.astype(str),
        "comissionamento": _txt(_col(df, "Comissionamento")),
        "origem_venda":    _txt(_col(df, "Origem da venda")),
        "origem_lead":     _txt(_col(df, "Origem do lead")),
        "utm_campaign":    _txt(_col(df, "UTM Campaign")),
        "utm_medium":      _txt(_col(df, "UTM Medium")),
        "utm_source":      _txt(_col(df, "UTM Source")),
        "midia":           _txt(_col(df, "Midias", "Mídias")),
        "sistema_origem":  _txt(_col(df, "Sistema de origem")),
    })[COLS_SF]

    avisos = []
    n_sem_data = int((out["data_assinatura"] == "").sum())
    if n_sem_data:
        avisos.append(f"{n_sem_data} linha(s) sem data de assinatura (não entram nos indicadores).")
    n_inv = int((out["pedido_valido"] == "0").sum())
    if n_inv:
        avisos.append(f"{n_inv} linha(s) com pedido vazio ou inválido (não ligam com o estoque).")
    rep = out[out["pedido_valido"] == "1"]["pedido"]
    n_rep = int(rep[rep.duplicated(keep=False)].nunique())
    if n_rep:
        avisos.append(f"{n_rep} número(s) de pedido repetido(s) em linhas diferentes.")
    return out, [], avisos


def processar_signdrive(df_raw: pd.DataFrame):
    """Retorna (df_normalizado | None, erros, avisos)."""
    df = df_raw.copy()
    df.columns = [str(c).strip() for c in df.columns]

    faltam = [c for c in ["NumeroProposta", "StatusPropostaFinal"] if c not in df.columns]
    if faltam:
        return None, [f"Colunas obrigatórias ausentes: {', '.join(faltam)}"], []

    prop = _txt(_col(df, "NumeroProposta"))
    doc = _col(df, "CpfCnpj")
    if doc.eq("").all():
        doc = _col(df, "Cnpj").where(_txt(_col(df, "Cnpj")) != "", _col(df, "Cpf"))

    out = pd.DataFrame({
        "proposta":         prop,
        "pedido":           prop.map(_pedido_num),
        "prefixo":          prop.str.extract(r"^([A-Za-z]+)", expand=False).fillna(""),
        "doc_hash":         doc.map(_hash_doc),
        "produto":          _txt(_col(df, "Produto")),
        "status_final":     _txt(_col(df, "StatusPropostaFinal")),
        "status_contrato":  _txt(_col(df, "StatusContrato")),
        "data_proposta":    _datas(_col(df, "DataProposta", "DataInclusao")).dt.strftime("%Y-%m-%d").fillna(""),
        "modelo":           _txt(_col(df, "Modelo")),
        "prazo":            _txt(_col(df, "Prazo")),
        "franquia":         _txt(_col(df, "Franquia")),
        "mensalidade":      _txt(_col(df, "ValorMensalidade")),
        "tipo_contratacao": _txt(_col(df, "TipoContratacao")),
    })[COLS_SD]

    avisos = []
    out = out[out["proposta"] != ""]
    dup = int(out["proposta"].duplicated().sum())
    if dup:
        avisos.append(f"{dup} proposta(s) repetida(s) no arquivo (ficou a última de cada).")
        out = out.drop_duplicates("proposta", keep="last")
    return out.reset_index(drop=True), [], avisos


def mesclar_signdrive(existente: pd.DataFrame, novo: pd.DataFrame) -> pd.DataFrame:
    """Sign & Drive acumula: proposta nova entra, proposta que já existia é atualizada."""
    if existente is None or existente.empty:
        return novo.copy()
    ex = existente.copy()
    for c in COLS_SD:
        if c not in ex.columns:
            ex[c] = ""
    ex = ex[~ex["proposta"].isin(set(novo["proposta"]))][COLS_SD]
    return pd.concat([ex, novo], ignore_index=True)


# ══════════════════════════════════════════════════════════════════════════════
# GOOGLE SHEETS
# ══════════════════════════════════════════════════════════════════════════════
@st.cache_resource
def _gc():
    import gspread
    from google.oauth2.service_account import Credentials
    info = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(info, scopes=[
        "https://spreadsheets.google.com/feeds",
        "https://www.googleapis.com/auth/drive",
    ])
    return gspread.authorize(creds)


def _email_servico() -> str:
    try:
        return str(dict(st.secrets["gcp_service_account"]).get("client_email", ""))
    except Exception:
        return ""


def _id_planilha(aba: str) -> str:
    if aba == ABA_LOG:
        aba = ABA_SF
    return str(_secret(CHAVE_SECRET[aba], ID_PLAN_PADRAO[aba]))


def _ws_ou_cria(sh, nome: str, linhas: int = 100, cols: int = 5):
    """Abre a aba; se não existir, aproveita a aba padrão vazia (Página1) ou cria uma nova."""
    import gspread
    try:
        return sh.worksheet(nome)
    except gspread.WorksheetNotFound:
        pass
    todas = sh.worksheets()
    if len(todas) == 1 and not todas[0].get_all_values():
        todas[0].update_title(nome)
        return todas[0]
    return sh.add_worksheet(title=nome, rows=max(linhas, 100), cols=max(cols, 5))


@st.cache_data(ttl=300, show_spinner=False)
def _ler_aba(nome: str) -> pd.DataFrame:
    import gspread
    sh = _gc().open_by_key(_id_planilha(nome))
    try:
        ws = sh.worksheet(nome)
    except gspread.WorksheetNotFound:
        return pd.DataFrame()
    vals = ws.get_all_values()
    if not vals:
        return pd.DataFrame()
    return pd.DataFrame(vals[1:], columns=vals[0])


def _gravar_aba(nome: str, df: pd.DataFrame):
    sh = _gc().open_by_key(_id_planilha(nome))
    mat = [list(df.columns)] + df.fillna("").astype(str).values.tolist()
    ws = _ws_ou_cria(sh, nome, len(mat) + 10, len(df.columns))
    ws.clear()
    ws.resize(rows=max(len(mat), 2), cols=max(len(df.columns), 1))
    for i in range(0, len(mat), 5000):
        ws.update(range_name=f"A{i + 1}", values=mat[i:i + 5000], value_input_option="RAW")
    _ler_aba.clear()


def _registrar_log(base: str, linhas: int, modo: str):
    """Anota quem subiu o quê e quando. Falha aqui não pode derrubar o upload."""
    try:
        sh = _gc().open_by_key(_id_planilha(ABA_LOG))
        ws = _ws_ou_cria(sh, ABA_LOG, 200, 5)
        if not ws.get_all_values():
            ws.append_row(["data_hora", "usuario", "base", "linhas", "modo"])
        agora = datetime.datetime.now(timezone(timedelta(hours=-3))).strftime("%d/%m/%Y %H:%M")
        ws.append_row([agora, st.session_state.get("auth_nome", "Sistema"), base, linhas, modo])
    except Exception:
        pass


def _msg_acesso(e: Exception) -> str:
    email = _email_servico() or "a conta de serviço (client_email dos Secrets)"
    return (f"Não consegui acessar a planilha das bases ({type(e).__name__}). "
            f"Confira se as planilhas **Salesforce** e **LM SD** estão compartilhadas como **Editor** com `{email}`.")


def _carregar_bases():
    """Retorna (sf, sd, aviso). Dados da sessão (upload sem acesso à planilha) têm prioridade."""
    sf = st.session_state.get("pb_sf")
    sd = st.session_state.get("pb_sd")
    aviso = ""
    try:
        if sf is None:
            sf = _ler_aba(ABA_SF)
        if sd is None:
            sd = _ler_aba(ABA_SD)
    except Exception as e:
        aviso = _msg_acesso(e)
    sf = sf if sf is not None else pd.DataFrame()
    sd = sd if sd is not None else pd.DataFrame()
    if not sf.empty:
        for c in COLS_SF:
            if c not in sf.columns:
                sf[c] = ""
    if not sd.empty:
        for c in COLS_SD:
            if c not in sd.columns:
                sd[c] = ""
    return sf, sd, aviso


@st.cache_data(ttl=120, show_spinner=False)
def _ler_estoque() -> pd.DataFrame:
    url = (f"https://docs.google.com/spreadsheets/d/{SHEET_ID_ESTOQUE}"
           f"/export?format=csv&gid={GID_ESTOQUE}")
    try:
        df = pd.read_csv(url, header=0, dtype=str)
        df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]
        for col in ["data_chegada", "data_entrega"]:
            if col in df.columns:
                df[col] = _datas(df[col])
        return df
    except Exception:
        return pd.DataFrame()


# ══════════════════════════════════════════════════════════════════════════════
# INDICADORES
# ══════════════════════════════════════════════════════════════════════════════
def periodos(ref: date):
    """Mês de `ref` até `ref` e o MESMO trecho do mês anterior (dia 1 até o mesmo dia)."""
    ini = ref.replace(day=1)
    fim_ant_mes = ini - timedelta(days=1)
    ini_ant = fim_ant_mes.replace(day=1)
    fim_ant = ini_ant.replace(day=min(ref.day, fim_ant_mes.day))
    return (ini, ref), (ini_ant, fim_ant)


def _datas_sf(sf: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(sf["data_assinatura"], errors="coerce").dt.date


def contar_assinaturas(sf: pd.DataFrame, ini: date, fim: date):
    """(contratos, carros). Cada linha do Salesforce é um contrato; carros = soma da quantidade."""
    if sf.empty:
        return 0, 0
    d = _datas_sf(sf)
    m = sf[(d >= ini) & (d <= fim)]
    carros = int(pd.to_numeric(m["qtd_veiculos"], errors="coerce").fillna(1).sum())
    return len(m), carros


def entregas_estoque(est: pd.DataFrame, ini: date, fim: date) -> pd.DataFrame:
    if est.empty or "data_entrega" not in est.columns or "status" not in est.columns:
        return pd.DataFrame()
    d = est["data_entrega"].dt.date
    return est[(est["status"].astype(str).str.strip() == "Entregue") & (d >= ini) & (d <= fim)]


def variacao(atual: int, anterior: int):
    if not anterior:
        return None
    return (atual / anterior - 1) * 100


def _curva(datas: pd.Series, ini: date, fim: date) -> list:
    """Acumulado por dia, do dia 1 do período até o último dia."""
    dias = pd.date_range(ini, fim)
    if datas is None or len(datas) == 0:
        return [0] * len(dias)
    s = pd.Series(1, index=pd.to_datetime(pd.Series(datas).dropna()))
    diario = s.groupby(level=0).sum().reindex(dias, fill_value=0)
    return diario.cumsum().tolist()


FERIADOS_FIXOS = {(1, 1), (21, 4), (1, 5), (7, 9), (12, 10), (2, 11), (15, 11), (25, 12)}


def dias_uteis(ini: date, fim: date) -> int:
    """Segunda a sexta, sem os feriados nacionais fixos."""
    if fim < ini:
        return 0
    return sum(1 for d in pd.date_range(ini, fim)
               if d.weekday() < 5 and (d.day, d.month) not in FERIADOS_FIXOS)


def fim_do_mes(d: date) -> date:
    prox = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return prox - timedelta(days=1)


def projetar(atual: int, ref: date):
    """Projeção linear por dia útil: (projetado, ritmo por dia útil) ou (None, None)."""
    ini = ref.replace(day=1)
    dec = dias_uteis(ini, ref)
    tot = dias_uteis(ini, fim_do_mes(ref))
    if dec <= 0 or tot <= 0:
        return None, None
    ritmo = atual / dec
    return int(round(ritmo * tot)), ritmo


def _chave_nome(v) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def _nome_exibicao(serie: pd.Series) -> dict:
    """chave normalizada -> grafia mais comum."""
    s = serie[serie.astype(str).str.strip() != ""].astype(str).str.strip()
    if s.empty:
        return {}
    df = pd.DataFrame({"n": s, "k": s.map(_chave_nome)})
    return df.groupby("k")["n"].agg(lambda x: x.value_counts().index[0]).to_dict()


def ranking_assinaturas(sf: pd.DataFrame, ini, fim, ini_a, fim_a) -> pd.DataFrame:
    if sf.empty:
        return pd.DataFrame()
    d = _datas_sf(sf)
    base = sf.copy()
    base["_k"] = base["proprietario"].map(_chave_nome)
    base["_q"] = pd.to_numeric(base["qtd_veiculos"], errors="coerce").fillna(1)
    nomes = _nome_exibicao(sf["proprietario"])

    def agrega(mask):
        g = base[mask].groupby("_k").agg(carros=("_q", "sum"), contratos=("_q", "size"))
        return g

    at = agrega((d >= ini) & (d <= fim))
    an = agrega((d >= ini_a) & (d <= fim_a))
    r = at.join(an, how="outer", lsuffix="", rsuffix="_ant").fillna(0).astype(int)
    r = r.rename(columns={"carros_ant": "carros_mes_ant", "contratos_ant": "contratos_mes_ant"})
    r["vendedor"] = [nomes.get(k, "(sem vendedor)") if k else "(sem vendedor)" for k in r.index]
    r = r[(r["carros"] > 0) | (r["carros_mes_ant"] > 0)]
    r = r.sort_values(["carros", "contratos", "carros_mes_ant"], ascending=False).reset_index(drop=True)
    r.insert(0, "#", range(1, len(r) + 1))
    r["variacao"] = r.apply(lambda x: "novo" if x["carros_mes_ant"] == 0
                            else f"{(x['carros'] / x['carros_mes_ant'] - 1) * 100:+.0f}%", axis=1)
    return r[["#", "vendedor", "carros", "contratos", "carros_mes_ant", "variacao"]]


def ranking_entregas(est: pd.DataFrame, sf: pd.DataFrame, ini, fim, ini_a, fim_a) -> pd.DataFrame:
    """Entregas por vendedor. Vendedor = consultor do estoque; se vazio, proprietário no Salesforce pelo pedido."""
    if est.empty or "data_entrega" not in est.columns:
        return pd.DataFrame()
    e = est.copy()
    cons = e["consultor"].fillna("").astype(str).str.strip() if "consultor" in e.columns \
        else pd.Series([""] * len(e), index=e.index)
    if not sf.empty and "pedido" in e.columns:
        mp = (sf[sf["pedido_valido"] == "1"].drop_duplicates("pedido")
              .set_index("pedido")["proprietario"].to_dict())
        via_sf = e["pedido"].map(_pedido_num).map(mp).fillna("")
        cons = cons.where(cons != "", via_sf)
    e["_v"] = cons
    nomes = _nome_exibicao(pd.concat([cons, sf["proprietario"]] if not sf.empty else [cons]))
    e["_k"] = e["_v"].map(_chave_nome)

    def agrega(a, b):
        x = entregas_estoque(e, a, b)
        return x.groupby("_k").size() if not x.empty else pd.Series(dtype=int)

    r = pd.DataFrame({"entregas": agrega(ini, fim), "entregas_mes_ant": agrega(ini_a, fim_a)}).fillna(0).astype(int)
    if r.empty:
        return r
    r["vendedor"] = [nomes.get(k, "(sem vendedor)") if k else "(sem vendedor)" for k in r.index]
    r = r.sort_values(["entregas", "entregas_mes_ant"], ascending=False).reset_index(drop=True)
    r.insert(0, "#", range(1, len(r) + 1))
    r["variacao"] = r.apply(lambda x: "novo" if x["entregas_mes_ant"] == 0
                            else f"{(x['entregas'] / x['entregas_mes_ant'] - 1) * 100:+.0f}%", axis=1)
    return r[["#", "vendedor", "entregas", "entregas_mes_ant", "variacao"]]



OPCOES_PERIODO = ["Mês atual (até o dia)", "Mês anterior inteiro", "Últimos 90 dias",
                  "Últimos 12 meses", "Toda a base"]


def intervalo_periodo(opcao: str, ref: date):
    """(ini, fim, ini_ant, fim_ant). ini None = sem filtro de data; ini_ant None = sem comparação."""
    if opcao.startswith("Mês atual"):
        (a, b), (c, d) = periodos(ref)
        return a, b, c, d
    if opcao.startswith("Mês anterior"):
        fim_ant_mes = ref.replace(day=1) - timedelta(days=1)
        ini = fim_ant_mes.replace(day=1)
        fim = fim_ant_mes
        f2 = ini - timedelta(days=1)
        return ini, fim, f2.replace(day=1), f2
    if opcao.startswith("Últimos 90"):
        ini = ref - timedelta(days=89)
        return ini, ref, ini - timedelta(days=90), ini - timedelta(days=1)
    if opcao.startswith("Últimos 12"):
        ini = ref - timedelta(days=364)
        return ini, ref, ini - timedelta(days=365), ini - timedelta(days=1)
    return None, None, None, None


def _num_br(serie: pd.Series) -> pd.Series:
    s = serie.fillna("").astype(str).str.strip()
    virg = s.str.contains(",", regex=False)
    s = s.where(~virg, s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
    s = s.str.replace(r"[^\d.\-]", "", regex=True)
    return pd.to_numeric(s, errors="coerce")


def ranking_grupo(sf: pd.DataFrame, coluna: str, ini, fim, ini_a, fim_a) -> pd.DataFrame:
    """Contratos e carros assinados agrupados por uma coluna (campanha, mídia, origem...)."""
    if sf.empty or coluna not in sf.columns:
        return pd.DataFrame()
    d = _datas_sf(sf)
    base = sf.copy()
    base["_k"] = base[coluna].map(_chave_nome)
    base["_q"] = pd.to_numeric(base["qtd_veiculos"], errors="coerce").fillna(1)
    nomes = _nome_exibicao(sf[coluna])

    def ag(mask):
        return base[mask].groupby("_k").agg(carros=("_q", "sum"), contratos=("_q", "size"))

    m_at = d.notna() if ini is None else (d >= ini) & (d <= fim)
    at = ag(m_at)
    if at.empty:
        return pd.DataFrame()
    r = at.copy()
    com_ant = ini_a is not None
    if com_ant:
        an = ag((d >= ini_a) & (d <= fim_a))
        r = r.join(an, how="outer", rsuffix="_ant").fillna(0)
    r = r.astype(int)
    r["grupo"] = [nomes.get(k, "(não informado)") if k else "(não informado)" for k in r.index]
    r = r.sort_values("contratos", ascending=False).reset_index(drop=True)
    tot = r["contratos"].sum()
    r["pct"] = r["contratos"].map(lambda x: f"{x / tot * 100:.0f}%" if tot else "")
    cols = ["grupo", "contratos", "carros", "pct"]
    if com_ant:
        r["variacao"] = r.apply(lambda x: "novo" if x["contratos_ant"] == 0 and x["contratos"] > 0
                                else ("—" if x["contratos_ant"] == 0
                                      else f"{(x['contratos'] / x['contratos_ant'] - 1) * 100:+.0f}%"), axis=1)
        cols += ["contratos_ant", "variacao"]
    return r[cols]


def _mapa_modelos(est: pd.DataFrame, sd: pd.DataFrame) -> dict:
    """pedido -> modelo. O estoque tem prioridade; Sign & Drive completa o que faltar."""
    mp = {}
    if not sd.empty:
        for p_, m_ in zip(sd["pedido"], sd["modelo"]):
            if p_ and str(m_).strip():
                mp[p_] = str(m_).strip().upper()
    if not est.empty and "pedido" in est.columns and "modelo" in est.columns:
        for p_, m_ in zip(est["pedido"].map(_pedido_num), est["modelo"].fillna("").astype(str)):
            if p_ and m_.strip():
                mp[p_] = m_.strip().upper()
    return mp


def ranking_modelos(sf, est, sd, ini, fim, ini_a, fim_a):
    """(tabela, carros_identificados, carros_total). Modelo vem do estoque ou do Sign & Drive, pelo pedido."""
    if sf.empty:
        return pd.DataFrame(), 0, 0
    mp = _mapa_modelos(est, sd)
    d = _datas_sf(sf)
    base = sf.copy()
    base["_q"] = pd.to_numeric(base["qtd_veiculos"], errors="coerce").fillna(1)
    base["_m"] = [mp.get(p_, "") if v == "1" else "" for p_, v in zip(base["pedido"], base["pedido_valido"])]

    def ag(mask):
        x = base[mask]
        return x[x["_m"] != ""].groupby("_m")["_q"].sum(), x["_q"].sum(), x[x["_m"] != ""]["_q"].sum()

    at, tot, ident = ag((d >= ini) & (d <= fim))
    an, _, _ = ag((d >= ini_a) & (d <= fim_a))
    r = pd.DataFrame({"carros": at, "carros_ant": an}).fillna(0).astype(int)
    r = r[(r["carros"] > 0) | (r["carros_ant"] > 0)]
    if r.empty:
        return r, int(ident), int(tot)
    r = r.sort_values(["carros", "carros_ant"], ascending=False).reset_index()
    r = r.rename(columns={"index": "modelo", "_m": "modelo"})
    s_at = r["carros"].sum()
    r["pct"] = r["carros"].map(lambda x: f"{x / s_at * 100:.0f}%" if s_at else "")
    r["variacao"] = r.apply(lambda x: "novo" if x["carros_ant"] == 0 and x["carros"] > 0
                            else ("—" if x["carros_ant"] == 0
                                  else f"{(x['carros'] / x['carros_ant'] - 1) * 100:+.0f}%"), axis=1)
    r.insert(0, "#", range(1, len(r) + 1))
    return r[["#", "modelo", "carros", "pct", "carros_ant", "variacao"]], int(ident), int(tot)


def funil_propostas(cr: pd.DataFrame) -> dict:
    """Etapas aninhadas: propostas > aprovadas > com pedido no Salesforce > entregues."""
    st_ = cr["status_final"].astype(str).str.upper().str.strip()
    aprov = cr[st_ == "APROVADO"]
    recus = int((st_ == "RECUSADO").sum())
    com_ped = aprov[aprov["ligacao"].isin(["Pedido (confirmado)", "CPF/CNPJ (provável)"])]
    entreg = com_ped[com_ped["entregue"]]
    return {
        "propostas": len(cr), "aprovadas": len(aprov), "recusadas": recus,
        "outras": len(cr) - len(aprov) - recus,
        "com_pedido": len(com_ped),
        "com_pedido_confirmado": int((com_ped["ligacao"] == "Pedido (confirmado)").sum()),
        "entregues": len(entreg),
    }


def _pct(a, b) -> str:
    return f"{a / b * 100:.0f}%" if b else "—"


def _funil_html(f: dict) -> str:
    tot = max(f["propostas"], 1)
    etapas = [
        ("Propostas", f["propostas"], "", AZUL),
        ("Aprovadas", f["aprovadas"], f"{_pct(f['aprovadas'], f['propostas'])} das propostas", "#3b5b7e"),
        ("Com pedido no Salesforce", f["com_pedido"], f"{_pct(f['com_pedido'], f['aprovadas'])} das aprovadas", DOURADO),
        ("Entregues", f["entregues"], f"{_pct(f['entregues'], f['com_pedido'])} dos com pedido", VERDE),
    ]
    linhas = []
    for nome, v, conv, cor in etapas:
        w = max(v / tot * 100, 3) if v else 3
        linhas.append(
            f"<div class='pb-fl'><div class='pb-fl-nm'>{nome}</div>"
            f"<div class='pb-fl-tr'><div class='pb-fl-br' style='width:{w:.1f}%;background:{cor}'>{v}</div></div>"
            f"<div class='pb-fl-cv'>{conv}</div></div>")
    linhas.append(
        f"<div class='pb-fl'><div class='pb-fl-nm' style='color:{VERMELHO}'>Recusadas</div>"
        f"<div class='pb-fl-tr'><div class='pb-fl-br' style='width:{max(f['recusadas'] / tot * 100, 3):.1f}%;"
        f"background:{VERMELHO}'>{f['recusadas']}</div></div>"
        f"<div class='pb-fl-cv'>{_pct(f['recusadas'], f['propostas'])} das propostas</div></div>")
    return "<div class='pb-funil'>" + "".join(linhas) + "</div>"


def _faixas_mensalidade(v: pd.Series, passo: int = 250) -> pd.Series:
    v = v.dropna()
    if v.empty:
        return pd.Series(dtype=int)
    lo = int(v.min() // passo * passo)
    hi = int(-(-v.max() // passo) * passo) + passo
    bins = list(range(lo, hi + 1, passo))
    rot = [f"{a:,}–{b - 1:,}".replace(",", ".") for a, b in zip(bins[:-1], bins[1:])]
    return pd.cut(v, bins=bins, labels=rot, right=False).value_counts().reindex(rot).fillna(0).astype(int)



def conciliar_sf_estoque(sf: pd.DataFrame, est: pd.DataFrame) -> pd.DataFrame:
    """Para cada linha do Salesforce, o que aconteceu com o veículo no estoque (chave: nº do pedido)."""
    if sf.empty:
        return pd.DataFrame()
    base = sf.copy()
    est_ok = not est.empty and "pedido" in est.columns
    if est_ok:
        e = est.copy()
        e["_ped"] = e["pedido"].map(_pedido_num)
        e = e[e["_ped"] != ""]
        e["_ent"] = (e["status"].astype(str).str.strip() == "Entregue").astype(int)
        agg = e.groupby("_ped").agg(
            veic_estoque=("_ent", "size"),
            entregues=("_ent", "sum"),
            status_estoque=("status", lambda s: " / ".join(sorted(set(map(str, s))))),
            data_entrega=("data_entrega", "max") if "data_entrega" in e.columns else ("_ent", "size"),
            modelo=("modelo", "first") if "modelo" in e.columns else ("_ent", "size"),
        ).reset_index().rename(columns={"_ped": "pedido"})
        base = base.merge(agg, on="pedido", how="left")
    else:
        for c in ["veic_estoque", "entregues", "status_estoque", "data_entrega", "modelo"]:
            base[c] = pd.NA

    def _sit(r):
        if r["pedido_valido"] != "1":
            return "Pedido inválido no Salesforce"
        if pd.isna(r["veic_estoque"]):
            return "Sem veículo no estoque"
        if r["entregues"] >= r["veic_estoque"]:
            return "Entregue"
        if r["entregues"] > 0:
            return "Parcialmente entregue"
        return "Em andamento"

    base["situacao"] = base.apply(_sit, axis=1)
    return base


def cruzar_signdrive(sd: pd.DataFrame, sf: pd.DataFrame, est: pd.DataFrame) -> pd.DataFrame:
    """Sign & Drive -> Salesforce (nº do pedido; senão CPF/CNPJ) -> estoque (nº do pedido)."""
    if sd.empty:
        return pd.DataFrame()
    sf_ok = sf[sf["pedido_valido"] == "1"] if not sf.empty else sf
    peds_sf = set(sf_ok["pedido"]) if not sf_ok.empty else set()
    docmap = (sf_ok[sf_ok["doc_hash"] != ""].groupby("doc_hash")["pedido"]
              .agg(lambda s: sorted(set(s))).to_dict()) if not sf_ok.empty else {}

    est_status = {}
    if not est.empty and "pedido" in est.columns:
        e = est.copy()
        e["_ped"] = e["pedido"].map(_pedido_num)
        for ped, g in e[e["_ped"] != ""].groupby("_ped"):
            sts = g["status"].astype(str).str.strip()
            est_status[ped] = "Entregue" if (sts == "Entregue").all() else " / ".join(sorted(set(sts)))

    fase_map = (sf_ok.sort_values("data_assinatura").drop_duplicates("pedido", keep="last")
                .set_index("pedido")["fase"].to_dict()) if not sf_ok.empty else {}

    lig, ped_sf, sit = [], [], []
    for _, r in sd.iterrows():
        if r["pedido"] and r["pedido"] in peds_sf:
            l, p = "Pedido (confirmado)", r["pedido"]
        else:
            ps = docmap.get(r["doc_hash"], []) if r["doc_hash"] else []
            if len(ps) == 1:
                l, p = "CPF/CNPJ (provável)", ps[0]
            elif len(ps) > 1:
                l, p = "CPF/CNPJ (ambíguo)", ", ".join(ps)
            else:
                l, p = "Sem pedido", ""
        lig.append(l)
        ped_sf.append(p)
        if l in ("Pedido (confirmado)", "CPF/CNPJ (provável)"):
            sit.append(est_status.get(p, "Sem veículo no estoque"))
        else:
            sit.append("")
    out = sd[["proposta", "produto", "status_final", "data_proposta", "modelo", "prazo",
              "franquia", "mensalidade"]].copy()
    out["ligacao"] = lig
    out["pedido_salesforce"] = ped_sf
    out["situacao_estoque"] = sit
    fases = [fase_map.get(p_, "") if l_ in ("Pedido (confirmado)", "CPF/CNPJ (provável)") else ""
             for p_, l_ in zip(ped_sf, lig)]
    out["fase_salesforce"] = fases
    out["entregue"] = [(a == "Entregue") or (b == "Entregue") for a, b in zip(sit, fases)]
    return out


# ══════════════════════════════════════════════════════════════════════════════
# COMPONENTES VISUAIS
# ══════════════════════════════════════════════════════════════════════════════
def _kpi(icone, titulo, atual, anterior, rot_ant):
    v = variacao(atual, anterior)
    if v is None:
        delta = f"<div class='pb-delta' style='color:{CINZA}'>sem base de comparação</div>"
    else:
        cor = VERDE if v > 0 else (VERMELHO if v < 0 else CINZA)
        seta = "▲" if v > 0 else ("▼" if v < 0 else "◼")
        delta = (f"<div class='pb-delta' style='color:{cor}'>{seta} {v:+.0f}% "
                 f"<span>vs {rot_ant} ({anterior})</span></div>")
    return (f"<div class='pb-kpi'><div class='pb-kpi-ic'>{icone}</div>"
            f"<div class='pb-kpi-val'>{atual}</div>"
            f"<div class='pb-kpi-lb'>{titulo}</div>{delta}</div>")


def _secao(txt):
    st.markdown(f"<div class='pb-sec'>{txt}</div>", unsafe_allow_html=True)


def _aviso_sem_planilha():
    email = _email_servico() or "a conta de serviço (client_email dos Secrets)"
    st.info("📌 As bases ficam guardadas nas planilhas **Salesforce** e **LM SD**, no Google Sheets. "
            f"Elas precisam estar compartilhadas como **Editor** com `{email}`.")


# ══════════════════════════════════════════════════════════════════════════════
# PDF
# ══════════════════════════════════════════════════════════════════════════════
def _distribuicao(dd: pd.DataFrame, col: str, sufixo: str = "") -> pd.DataFrame:
    g = dd.assign(_c=dd[col].astype(str).str.strip().replace("", "(vazio)"))
    t = g.groupby("_c").agg(qtd=("_c", "size"), media=("_v", "mean")).reset_index()
    t["_o"] = pd.to_numeric(t["_c"], errors="coerce")
    t = t.sort_values(["_o", "_c"]).drop(columns="_o")
    t["pct"] = t["qtd"].map(lambda x: f"{x / len(dd) * 100:.0f}%")
    t["media"] = t["media"].map(lambda x: "R$ " + f"{x:,.0f}".replace(",", ".") if pd.notna(x) else "-")
    t["_c"] = t["_c"].map(lambda x: f"{x}{sufixo}" if x != "(vazio)" else x)
    return t


def gerar_pdf(sf: pd.DataFrame, sd: pd.DataFrame, est: pd.DataFrame, ref: date) -> bytes:
    """Relatório completo em PDF com tudo que o painel mostra (sem filtros de critérios)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
                                    PageBreak, KeepTogether)

    cor_az, cor_do = colors.HexColor(AZUL), colors.HexColor(DOURADO)
    cor_bg, cor_bd = colors.HexColor("#f8f5f0"), colors.HexColor(BORDA)
    H1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=cor_az, spaceAfter=4)
    H2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=cor_az, spaceBefore=14, spaceAfter=6, keepWithNext=1)
    TX = ParagraphStyle("tx", fontName="Helvetica", fontSize=8.5, textColor=colors.HexColor("#475569"), leading=11)
    TXK = ParagraphStyle("txk", parent=TX, keepWithNext=1)
    NT = ParagraphStyle("nt", fontName="Helvetica-Oblique", fontSize=7.5, textColor=colors.HexColor(CINZA), leading=10, spaceBefore=3)

    def esc(t):
        return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def _numerica(vals):
        import re as _re
        return all(_re.fullmatch(r"[-+R$\s\d.,%/]*|novo|-", str(v)) or str(v).endswith((" das propostas", " das aprovadas", " dos com pedido")) for v in vals)

    def tabela(cab, linhas, larguras=None, alinha_dir_a_partir=1):
        dados = [cab] + [[str(c) for c in l] for l in linhas]
        t = Table(dados, colWidths=larguras, repeatRows=1, hAlign="LEFT")
        est_t = [
            ("BACKGROUND", (0, 0), (-1, 0), cor_az), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, cor_bg]),
            ("GRID", (0, 0), (-1, -1), 0.3, cor_bd),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        for j in range(len(cab)):
            if j >= alinha_dir_a_partir and _numerica([r[j] for r in dados[1:]]):
                est_t.append(("ALIGN", (j, 0), (j, -1), "RIGHT"))
        t.setStyle(TableStyle(est_t))
        return t

    def df_tab(df, cols, cab, larguras=None, max_linhas=None):
        d = df if max_linhas is None else df.head(max_linhas)
        return tabela(cab, d[cols].values.tolist(), larguras)

    def var_txt(a, b):
        v = variacao(a, b)
        return "-" if v is None else f"{v:+.0f}%"

    story = []
    agora = datetime.datetime.now(timezone(timedelta(hours=-3)))
    (ini, fim), (ini_a, fim_a) = periodos(ref)
    rot, rot_a = _rotulo_periodo(ini, fim), _rotulo_periodo(ini_a, fim_a)

    story.append(Paragraph("Carrera Signature - Relatório de Performance", H1))
    story.append(Paragraph(
        f"Posição até {ref:%d/%m/%Y} &nbsp;|&nbsp; gerado em {agora:%d/%m/%Y às %H:%M} (Brasília)", TX))
    story.append(Paragraph(
        f"Bases: Salesforce com {len(sf)} linhas, Sign &amp; Drive com {len(sd)} propostas"
        + (", estoque indisponível no momento" if est.empty else ", estoque atual")
        + ". Sem filtros de fase, fornecedor ou locadora.", NT))

    # 1. Indicadores
    ct, ca = contar_assinaturas(sf, ini, fim)
    ct_a, ca_a = contar_assinaturas(sf, ini_a, fim_a)
    ent = len(entregas_estoque(est, ini, fim))
    ent_a = len(entregas_estoque(est, ini_a, fim_a))
    story.append(Paragraph("1. Indicadores do mês", H2))
    story.append(tabela(
        ["Indicador", f"Atual ({rot})", f"Mês anterior ({rot_a})", "Variação"],
        [["Contratos assinados", ct, ct_a, var_txt(ct, ct_a)],
         ["Carros assinados", ca, ca_a, var_txt(ca, ca_a)],
         ["Entregas (estoque)", ent, ent_a, var_txt(ent, ent_a)]],
        [6 * cm, 4 * cm, 4.5 * cm, 2.5 * cm]))

    # 2. Projeção
    ini_ma, fim_ma = ini_a, fim_do_mes(ini_a)
    ct_ma, ca_ma = contar_assinaturas(sf, ini_ma, fim_ma)
    ent_ma = len(entregas_estoque(est, ini_ma, fim_ma))
    linhas = []
    for nome, atual, cheio in [("Contratos assinados", ct, ct_ma), ("Carros assinados", ca, ca_ma), ("Entregas", ent, ent_ma)]:
        proj, ritmo = projetar(atual, ref)
        linhas.append([nome, atual, "-" if proj is None else f"{ritmo:.1f}",
                       "-" if proj is None else proj, cheio, "-" if proj is None else var_txt(proj, cheio)])
    story.append(Paragraph("2. Projeção de fechamento do mês", H2))
    story.append(tabela(["Indicador", "Até hoje", "Por dia útil", "Projeção do mês",
                         f"{MESES[ini_ma.month - 1]}/{ini_ma.year} inteiro", "Variação"], linhas,
                        [4.6 * cm, 2.3 * cm, 2.5 * cm, 3 * cm, 3.2 * cm, 2 * cm]))
    story.append(Paragraph(
        f"Projeção linear pelo ritmo por dia útil ({dias_uteis(ini, ref)} de {dias_uteis(ini, fim_do_mes(ref))} dias úteis, "
        "sem fins de semana e feriados nacionais fixos). É uma estimativa, não uma meta.", NT))

    # 3. Rankings
    story.append(Paragraph("3. Ranking de vendedores", H2))
    ra = ranking_assinaturas(sf, ini, fim, ini_a, fim_a)
    story.append(Paragraph(f"<b>Carros assinados</b> - {rot} (variação contra {rot_a})", TXK))
    story.append(Spacer(1, 3))
    if ra.empty:
        story.append(Paragraph("Sem assinaturas no período.", NT))
    else:
        story.append(df_tab(ra, ["#", "vendedor", "carros", "contratos", "carros_mes_ant", "variacao"],
                            ["#", "Vendedor", "Carros", "Contratos", "Carros (mês ant.)", "Variação"],
                            [1 * cm, 6.8 * cm, 2 * cm, 2.2 * cm, 3 * cm, 2.2 * cm]))
    story.append(Spacer(1, 8))
    re_ = ranking_entregas(est, sf, ini, fim, ini_a, fim_a)
    story.append(Paragraph(f"<b>Entregas</b> - {rot} (variação contra {rot_a})", TXK))
    story.append(Spacer(1, 3))
    if re_.empty or re_["entregas"].sum() == 0:
        story.append(Paragraph("Sem entregas no período.", NT))
    else:
        story.append(df_tab(re_, ["#", "vendedor", "entregas", "entregas_mes_ant", "variacao"],
                            ["#", "Vendedor", "Entregas", "Entregas (mês ant.)", "Variação"],
                            [1 * cm, 8 * cm, 2.4 * cm, 3.6 * cm, 2.4 * cm]))
        story.append(Paragraph("Vendedor = consultor do estoque; se vazio, proprietário no Salesforce pelo pedido.", NT))

    # 4. Modelos
    story.append(Paragraph("4. Carros mais assinados (por modelo)", H2))
    rm, n_id, n_tot = ranking_modelos(sf, est, sd, ini, fim, ini_a, fim_a)
    if rm.empty:
        story.append(Paragraph("Não foi possível identificar o modelo dos carros assinados no período.", NT))
    else:
        story.append(df_tab(rm, ["#", "modelo", "carros", "pct", "carros_ant", "variacao"],
                            ["#", "Modelo", "Carros", "% do total", "Carros (mês ant.)", "Variação"],
                            [1 * cm, 6.8 * cm, 2 * cm, 2.4 * cm, 3 * cm, 2.2 * cm], max_linhas=20))
        story.append(Paragraph(f"Modelo identificado em {n_id} de {n_tot} carros assinados no período ({_pct(n_id, n_tot)}).", NT))

    # 5. Campanhas
    story.append(PageBreak())
    story.append(Paragraph("5. Contratos por campanha e origem", H2))
    sem_utm = (sf["utm_campaign"] == "").all() and (sf["origem_lead"] == "").all() and (sf["midia"] == "").all()
    if sem_utm:
        story.append(Paragraph("A base do Salesforce guardada não tem as colunas de campanha. Anexe o arquivo de novo.", NT))
    else:
        for titulo, col, topo in [("Campanha (UTM)", "utm_campaign", 20), ("Mídia", "midia", 15),
                                  ("Origem do lead", "origem_lead", 10)]:
            rg = ranking_grupo(sf, col, ini, fim, ini_a, fim_a)
            story.append(Paragraph(f"<b>{esc(titulo)}</b> - {rot} (comparação com {rot_a})", TXK))
            story.append(Spacer(1, 3))
            if rg.empty:
                story.append(Paragraph("Sem contratos no período.", NT))
            else:
                story.append(df_tab(rg, ["grupo", "contratos", "carros", "pct", "contratos_ant", "variacao"],
                                    [titulo.split(" (")[0], "Contratos", "Carros", "% contratos", "Contratos (ant.)", "Variação"],
                                    [6.6 * cm, 2.2 * cm, 2 * cm, 2.4 * cm, 2.6 * cm, 2 * cm], max_linhas=topo))
            story.append(Spacer(1, 8))

    # 6. Funil e distribuição
    story.append(Paragraph("6. Propostas Sign &amp; Drive", H2))
    if sd.empty:
        story.append(Paragraph("Sem relatório do Sign &amp; Drive carregado.", NT))
    else:
        cr = cruzar_signdrive(sd, sf, est)
        fn = funil_propostas(cr)
        story.append(Paragraph("<b>Funil das propostas</b> (toda a base)", TXK))
        story.append(Spacer(1, 3))
        story.append(tabela(
            ["Etapa", "Propostas", "Taxa"],
            [["Propostas", fn["propostas"], "100%"],
             ["Aprovadas", fn["aprovadas"], _pct(fn["aprovadas"], fn["propostas"]) + " das propostas"],
             ["Com pedido no Salesforce", fn["com_pedido"], _pct(fn["com_pedido"], fn["aprovadas"]) + " das aprovadas"],
             ["Entregues", fn["entregues"], _pct(fn["entregues"], fn["com_pedido"]) + " dos com pedido"],
             ["Recusadas (fora do funil)", fn["recusadas"], _pct(fn["recusadas"], fn["propostas"]) + " das propostas"]],
            [7 * cm, 3 * cm, 6 * cm]))
        story.append(Paragraph(
            f"Com pedido: {fn['com_pedido_confirmado']} pelo número do pedido e {fn['com_pedido'] - fn['com_pedido_confirmado']} "
            f"pelo CPF/CNPJ (provável). Outras situações fora do funil: {fn['outras']}.", NT))

        dd = cr[cr["status_final"].astype(str).str.upper().str.strip() == "APROVADO"].copy()
        story.append(Spacer(1, 6))
        story.append(Paragraph("<b>Mensalidade, prazo e franquia</b> (propostas aprovadas)", TXK))
        story.append(Spacer(1, 3))
        if dd.empty:
            story.append(Paragraph("Nenhuma proposta aprovada.", NT))
        else:
            dd["_v"] = _num_br(dd["mensalidade"])
            v = dd["_v"].dropna()
            br = lambda x: "R$ " + f"{x:,.0f}".replace(",", ".")
            if len(v):
                story.append(tabela(["Propostas", "Mensalidade média", "Mediana", "Menor", "Maior"],
                                    [[len(dd), br(v.mean()), br(v.median()), br(v.min()), br(v.max())]],
                                    [3 * cm, 4 * cm, 3.4 * cm, 3 * cm, 3 * cm], alinha_dir_a_partir=0))
            story.append(Spacer(1, 6))
            for tit, col, suf in [("Prazo", "prazo", " meses"), ("Franquia", "franquia", " km"), ("Modelo", "modelo", "")]:
                t = _distribuicao(dd, col, suf)
                story.append(KeepTogether([
                    Paragraph(f"<b>{tit}</b>", TX), Spacer(1, 2),
                    df_tab(t, ["_c", "qtd", "pct", "media"], [tit, "Propostas", "%", "Mensalidade média"],
                           [5 * cm, 3 * cm, 2.4 * cm, 4 * cm], max_linhas=15), Spacer(1, 6)]))
            fx = _faixas_mensalidade(dd["_v"])
            if len(fx):
                story.append(KeepTogether([
                    Paragraph("<b>Faixas de mensalidade (R$)</b>", TX), Spacer(1, 2),
                    tabela(["Faixa", "Propostas", "%"],
                           [[k, int(n), f"{n / len(dd) * 100:.0f}%"] for k, n in fx.items() if n > 0],
                           [5 * cm, 3 * cm, 2.4 * cm])]))

        # 7. Conciliação
        story.append(Paragraph("7. Conciliação Sign &amp; Drive x Salesforce", H2))
        cont = cr["ligacao"].value_counts()
        story.append(tabela(["Ligação", "Propostas"],
                            [[k, int(cont.get(k, 0))] for k in ["Pedido (confirmado)", "CPF/CNPJ (provável)",
                                                                "CPF/CNPJ (ambíguo)", "Sem pedido"]],
                            [7 * cm, 3 * cm]))

    # 8. Salesforce x estoque
    story.append(Paragraph("8. Salesforce x estoque (assinados no mês)", H2))
    conc = conciliar_sf_estoque(sf, est)
    dconc = _datas_sf(conc)
    cm_ = conc[(dconc >= ini) & (dconc <= fim)]
    if cm_.empty:
        story.append(Paragraph("Nenhum contrato assinado no período.", NT))
    else:
        c2 = cm_["situacao"].value_counts()
        story.append(tabela(["Situação", "Contratos"], [[k, int(n)] for k, n in c2.items()], [7 * cm, 3 * cm]))

    # 9. Inconsistências
    story.append(Paragraph("9. Inconsistências", H2))
    inv = sf[sf["pedido_valido"] != "1"]
    rep = sf[(sf["pedido_valido"] == "1") & sf["pedido"].duplicated(keep=False)]
    linhas = [["Linhas do Salesforce", len(sf)], ["Pedido vazio ou inválido", len(inv)],
              ["Linhas com pedido repetido", len(rep)]]
    if not sd.empty:
        linhas += [["Propostas Sign & Drive", len(sd)], ["Propostas sem CPF/CNPJ", int((sd["doc_hash"] == "").sum())]]
    story.append(tabela(["Item", "Quantidade"], linhas, [7 * cm, 3 * cm]))
    if len(inv):
        g = inv.groupby("fornecedor").size().sort_values(ascending=False).reset_index(name="n")
        g["fornecedor"] = g["fornecedor"].replace("", "(sem fornecedor)")
        story.append(Spacer(1, 6))
        story.append(Paragraph("<b>Pedido vazio ou inválido, por fornecedor</b>", TXK))
        story.append(Spacer(1, 2))
        story.append(df_tab(g, ["fornecedor", "n"], ["Fornecedor", "Linhas"], [7 * cm, 3 * cm], max_linhas=15))

    def rodape(c, doc):
        c.saveState()
        c.setFont("Helvetica", 7)
        c.setFillColor(colors.HexColor(CINZA))
        c.drawString(1.5 * cm, 0.9 * cm, f"Carrera Signature - Performance - {agora:%d/%m/%Y %H:%M}")
        c.drawRightString(A4[0] - 1.5 * cm, 0.9 * cm, f"Página {doc.page}")
        c.setStrokeColor(cor_do)
        c.setLineWidth(1.2)
        c.line(1.5 * cm, A4[1] - 1.0 * cm, A4[0] - 1.5 * cm, A4[1] - 1.0 * cm)
        c.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.5 * cm, rightMargin=1.5 * cm,
                            topMargin=1.5 * cm, bottomMargin=1.6 * cm,
                            title="Carrera Signature - Performance")
    doc.build(story, onFirstPage=rodape, onLaterPages=rodape)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════════
# RENDER
# ══════════════════════════════════════════════════════════════════════════════
def render(pode_editar: bool = False):
    st.markdown(CSS, unsafe_allow_html=True)

    sf, sd, aviso = _carregar_bases()
    est = _ler_estoque()

    if not sf.empty:
        pc1, pc2, _pc3 = st.columns([1.3, 1.6, 4])
        ref_pdf = st.session_state.get("pb_ref", _hoje())
        if pc1.button("📄 Gerar PDF", key="pb_pdf_btn", use_container_width=True):
            try:
                with st.spinner("Montando o PDF..."):
                    st.session_state["pb_pdf"] = (
                        f"performance_{ref_pdf:%Y-%m-%d}.pdf", gerar_pdf(sf, sd, est, ref_pdf))
            except Exception as e:
                st.session_state.pop("pb_pdf", None)
                st.error(f"Não consegui gerar o PDF: {e}")
        if st.session_state.get("pb_pdf"):
            nome_pdf, dados_pdf = st.session_state["pb_pdf"]
            pc2.download_button("⬇️ Baixar PDF", data=dados_pdf, file_name=nome_pdf,
                                mime="application/pdf", use_container_width=True, key="pb_pdf_dl")

    nomes_abas = ["📊 Indicadores", "📣 Campanhas", "🧮 Propostas S&D", "🔗 Conciliação", "⚠️ Inconsistências"]
    if pode_editar:
        nomes_abas.append("📤 Bases (upload)")
    abas = st.tabs(nomes_abas)

    if aviso and aviso != "sem_planilha":
        st.warning(aviso)

    # ── INDICADORES ───────────────────────────────────────────────────────────
    with abas[0]:
        if sf.empty:
            if pode_editar:
                st.info("Ainda não há base do Salesforce carregada. Use a aba **📤 Bases (upload)**.")
            else:
                st.info("Ainda não há base do Salesforce carregada. Peça para um Staff anexar. "
                        f"(Perfil logado: {st.session_state.get('auth_tipo', '—') or '—'} · "
                        "o upload só aparece para Staff com permissão de edição.)")
        else:
            c1, c2 = st.columns([2, 5])
            with c1:
                ref = st.date_input("📅 Até o dia", value=_hoje(), max_value=_hoje(),
                                    key="pb_ref", format="DD/MM/YYYY")
            with st.expander("⚙️ Critérios (opcional)"):
                f1, f2, f3 = st.columns(3)
                fases = sorted([x for x in sf["fase"].unique() if x])
                forn = sorted([x for x in sf["fornecedor"].unique() if x])
                with f1:
                    sel_fase = st.multiselect("Fases (Salesforce)", fases, default=fases, key="pb_fases")
                with f2:
                    sel_forn = st.multiselect("Fornecedor (Salesforce)", forn, default=forn, key="pb_forn")
                with f3:
                    locs = (sorted([x for x in est["locadora"].dropna().astype(str).unique() if x])
                            if not est.empty and "locadora" in est.columns else [])
                    sel_loc = st.multiselect("Locadora (estoque)", locs, default=locs, key="pb_locs")
                st.caption("Fase e Fornecedor valem para contratos e carros. Locadora vale para entregas. "
                           "Linhas sem fornecedor continuam contando.")

            sf_f = sf[sf["fase"].isin(sel_fase)] if sel_fase else sf.iloc[0:0]
            if forn and sel_forn:
                sf_f = sf_f[sf_f["fornecedor"].isin(sel_forn) | (sf_f["fornecedor"] == "")]
            est_f = est
            if locs and sel_loc and not est.empty:
                est_f = est[est["locadora"].astype(str).isin(sel_loc)]

            (ini, fim), (ini_a, fim_a) = periodos(ref)
            rot, rot_a = _rotulo_periodo(ini, fim), _rotulo_periodo(ini_a, fim_a)

            ct, ca = contar_assinaturas(sf_f, ini, fim)
            ct_a, ca_a = contar_assinaturas(sf_f, ini_a, fim_a)
            ent = len(entregas_estoque(est_f, ini, fim))
            ent_a = len(entregas_estoque(est_f, ini_a, fim_a))

            st.markdown(
                f"<div class='pb-nota'>Período atual: <b>{rot}</b> · comparação com o mesmo trecho do mês anterior: "
                f"<b>{rot_a}</b></div>", unsafe_allow_html=True)
            st.markdown(
                "<div class='pb-kpis'>"
                + _kpi("✍️", "Contratos assinados", ct, ct_a, rot_a)
                + _kpi("🚗", "Carros assinados", ca, ca_a, rot_a)
                + _kpi("✅", "Entregas do mês", ent, ent_a, rot_a)
                + "</div>", unsafe_allow_html=True)
            if est.empty:
                st.warning("Não consegui ler o estoque agora; o número de entregas pode estar zerado por isso.")

            # ── Projeção do mês ──────────────────────────────────────────────
            _secao("🎯 Projeção de fechamento do mês")
            ini_cheio_a, fim_cheio_a = ini_a, fim_do_mes(ini_a)
            ct_full_a, ca_full_a = contar_assinaturas(sf_f, ini_cheio_a, fim_cheio_a)
            ent_full_a = len(entregas_estoque(est_f, ini_cheio_a, fim_cheio_a))
            du_dec, du_tot = dias_uteis(ini, ref), dias_uteis(ini, fim_do_mes(ref))
            st.markdown(
                f"<div class='pb-nota'>Projeção linear pelo ritmo por <b>dia útil</b> "
                f"({du_dec} de {du_tot} dias úteis do mês, sem fins de semana e feriados nacionais fixos). "
                f"Comparada com o <b>mês anterior inteiro</b>. É uma estimativa, não uma meta.</div>",
                unsafe_allow_html=True)
            nome_mes_ant = f"{MESES[ini_a.month - 1]}/{ini_a.year}"
            cards = []
            for ic, tit, atual, full_a in [("✍️", "Contratos", ct, ct_full_a),
                                           ("🚗", "Carros assinados", ca, ca_full_a),
                                           ("✅", "Entregas", ent, ent_full_a)]:
                proj, ritmo = projetar(atual, ref)
                if proj is None:
                    cards.append(f"<div class='pb-kpi'><div class='pb-kpi-ic'>{ic}</div>"
                                 f"<div class='pb-kpi-val'>—</div><div class='pb-kpi-lb'>{tit} (projeção)</div></div>")
                    continue
                v = variacao(proj, full_a)
                if v is None:
                    dl = f"<div class='pb-delta' style='color:{CINZA}'>sem base de comparação</div>"
                else:
                    cor = VERDE if v > 0 else (VERMELHO if v < 0 else CINZA)
                    seta = "▲" if v > 0 else ("▼" if v < 0 else "◼")
                    dl = (f"<div class='pb-delta' style='color:{cor}'>{seta} {v:+.0f}% "
                          f"<span>vs {nome_mes_ant} inteiro ({full_a})</span></div>")
                cards.append(f"<div class='pb-kpi'><div class='pb-kpi-ic'>{ic}</div>"
                             f"<div class='pb-kpi-val'>{proj}</div>"
                             f"<div class='pb-kpi-lb'>{tit} — projeção</div>"
                             f"<div class='pb-nota' style='margin:6px 0 0'>hoje {atual} · {ritmo:.1f} por dia útil</div>{dl}</div>")
            st.markdown("<div class='pb-kpis'>" + "".join(cards) + "</div>", unsafe_allow_html=True)

            # ── Rankings de vendedores ───────────────────────────────────────
            _secao("🏆 Ranking de vendedores")
            st.markdown(f"<div class='pb-nota'>Período: <b>{rot}</b> · variação contra <b>{rot_a}</b></div>",
                        unsafe_allow_html=True)
            r1, r2 = st.columns(2)
            with r1:
                st.markdown("**Carros assinados**")
                ra = ranking_assinaturas(sf_f, ini, fim, ini_a, fim_a)
                if ra.empty:
                    st.info("Sem assinaturas no período.")
                else:
                    st.dataframe(ra.rename(columns={"vendedor": "Vendedor", "carros": "Carros",
                                                    "contratos": "Contratos", "carros_mes_ant": "Carros (mês ant.)",
                                                    "variacao": "Variação"}),
                                 use_container_width=True, hide_index=True, height=min(80 + 35 * len(ra), 480))
            with r2:
                st.markdown("**Entregas**")
                re_ = ranking_entregas(est_f, sf_f, ini, fim, ini_a, fim_a)
                if re_.empty or re_["entregas"].sum() == 0:
                    st.info("Sem entregas no período.")
                else:
                    st.dataframe(re_.rename(columns={"vendedor": "Vendedor", "entregas": "Entregas",
                                                     "entregas_mes_ant": "Entregas (mês ant.)",
                                                     "variacao": "Variação"}),
                                 use_container_width=True, hide_index=True, height=min(80 + 35 * len(re_), 480))
                    st.caption("Vendedor = consultor do estoque; se estiver vazio, usa o proprietário do Salesforce pelo pedido.")

            # ── Modelos mais assinados
            _secao("🚘 Carros mais assinados (por modelo)")
            rm, n_id, n_tot = ranking_modelos(sf_f, est_f if not est_f.empty else est, sd, ini, fim, ini_a, fim_a)
            if n_tot == 0:
                st.info("Sem assinaturas no período.")
            elif rm.empty:
                st.warning("Não consegui identificar o modelo de nenhum carro assinado no período. "
                           "O modelo vem do estoque e do Sign & Drive, ligados pelo número do pedido.")
            else:
                mc1, mc2 = st.columns([3, 2])
                with mc1:
                    st.dataframe(rm.rename(columns={"modelo": "Modelo", "carros": "Carros", "pct": "% do total",
                                                    "carros_ant": "Carros (mês ant.)", "variacao": "Variação"}),
                                 use_container_width=True, hide_index=True, height=min(80 + 35 * len(rm), 420))
                with mc2:
                    top = rm.head(10).set_index("modelo")["carros"]
                    st.bar_chart(top, horizontal=True, color=DOURADO, height=min(60 + 32 * len(top), 380))
                st.caption(f"Modelo identificado em {n_id} de {n_tot} carros assinados no período "
                           f"({_pct(n_id, n_tot)}). O restante não tem o pedido ligado ao estoque nem ao Sign & Drive. "
                           "O estoque pode trazer o nome do modelo mais detalhado que o Sign & Drive.")

            _secao("📈 Acumulado por dia — mês atual x mês anterior")
            g1, g2 = st.columns(2)
            n = ref.day
            with g1:
                st.caption("Contratos assinados")
                d_at = _datas_sf(sf_f)
                a = _curva(d_at[(d_at >= ini) & (d_at <= fim)], ini, fim)
                b = _curva(d_at[(d_at >= ini_a) & (d_at <= fim_a)], ini_a, fim_a)
                dfc = pd.DataFrame({rot: pd.Series(a, index=range(1, len(a) + 1)),
                                    rot_a: pd.Series(b, index=range(1, len(b) + 1))}).reindex(range(1, n + 1))
                st.line_chart(dfc, height=240, color=[DOURADO, "#94a3b8"])
            with g2:
                st.caption("Entregas (estoque)")
                e_at = entregas_estoque(est_f, ini, fim)
                e_an = entregas_estoque(est_f, ini_a, fim_a)
                a = _curva(e_at["data_entrega"].dt.date if not e_at.empty else None, ini, fim)
                b = _curva(e_an["data_entrega"].dt.date if not e_an.empty else None, ini_a, fim_a)
                dfe = pd.DataFrame({rot: pd.Series(a, index=range(1, len(a) + 1)),
                                    rot_a: pd.Series(b, index=range(1, len(b) + 1))}).reindex(range(1, n + 1))
                st.line_chart(dfe, height=240, color=[AZUL, "#94a3b8"])

    # ── CAMPANHAS ─────────────────────────────────────────────────────────────
    with abas[1]:
        if sf.empty:
            st.info("Carregue a base do Salesforce para ver os contratos por campanha.")
        elif (sf["utm_campaign"] == "").all() and (sf["origem_lead"] == "").all() and (sf["midia"] == "").all():
            st.warning("A base do Salesforce guardada ainda não tem as colunas de campanha. "
                       + ("Anexe o arquivo do Salesforce de novo na aba **📤 Bases (upload)**."
                          if pode_editar else "Peça para um Staff anexar o arquivo de novo."))
        else:
            ref_c = st.session_state.get("pb_ref", _hoje())
            c1, c2 = st.columns(2)
            with c1:
                per = st.selectbox("Período", OPCOES_PERIODO, key="pb_camp_per")
            GRUPOS = {"Campanha (UTM)": "utm_campaign", "Mídia": "midia", "Origem do lead": "origem_lead",
                      "Fonte (UTM Source)": "utm_source", "Meio (UTM Medium)": "utm_medium",
                      "Sistema de origem": "sistema_origem", "Origem da venda": "origem_venda"}
            with c2:
                gnome = st.selectbox("Agrupar por", list(GRUPOS), key="pb_camp_grp")
            i_c, f_c, ia_c, fa_c = intervalo_periodo(per, ref_c)
            rg = ranking_grupo(sf, GRUPOS[gnome], i_c, f_c, ia_c, fa_c)
            if i_c is not None:
                st.markdown(f"<div class='pb-nota'>Contratos assinados de <b>{i_c:%d/%m/%Y}</b> a <b>{f_c:%d/%m/%Y}</b>"
                            + (f" · comparação com <b>{ia_c:%d/%m/%Y}</b> a <b>{fa_c:%d/%m/%Y}</b>" if ia_c else "")
                            + "</div>", unsafe_allow_html=True)
            if rg.empty:
                st.info("Sem contratos assinados no período.")
            else:
                tot_c = int(rg["contratos"].sum())
                ni = int(rg.loc[rg["grupo"] == "(não informado)", "contratos"].sum())
                k1, k2, k3 = st.columns(3)
                k1.metric("Contratos", tot_c)
                k2.metric("Carros", int(rg["carros"].sum()))
                k3.metric("Sem informação de " + gnome.split(" (")[0].lower(), f"{ni} ({_pct(ni, tot_c)})")
                t1, t2 = st.columns([3, 2])
                nomes_col = {"grupo": gnome.split(" (")[0], "contratos": "Contratos", "carros": "Carros",
                             "pct": "% dos contratos", "contratos_ant": "Contratos (anterior)", "variacao": "Variação"}
                with t1:
                    st.dataframe(rg.rename(columns=nomes_col), use_container_width=True, hide_index=True,
                                 height=min(80 + 35 * len(rg), 520))
                with t2:
                    top = rg.head(12).set_index("grupo")["contratos"]
                    st.bar_chart(top, horizontal=True, color=DOURADO, height=min(60 + 32 * len(top), 460))
                st.caption("Cada linha do Salesforce com data de assinatura conta como um contrato; carros = soma da quantidade "
                           "de veículos. Agrupamento sem diferenciar maiúscula, acento ou espaço duplo.")

    # ── PROPOSTAS SIGN & DRIVE ────────────────────────────────────────────────
    with abas[2]:
        if sd.empty:
            st.info("Carregue o relatório do Sign & Drive para ver o funil e a distribuição das propostas.")
        else:
            ref_p = st.session_state.get("pb_ref", _hoje())
            per_p = st.selectbox("Propostas feitas em", OPCOES_PERIODO, index=4, key="pb_sd_per")
            i_p, f_p, _, _ = intervalo_periodo(per_p, ref_p)
            cr_all = cruzar_signdrive(sd, sf, est)
            dprop = pd.to_datetime(cr_all["data_proposta"], errors="coerce").dt.date
            cr_p = cr_all if i_p is None else cr_all[(dprop >= i_p) & (dprop <= f_p)]
            if cr_p.empty:
                st.info("Nenhuma proposta no período.")
            else:
                _secao("🔻 Funil das propostas")
                fn = funil_propostas(cr_p)
                st.markdown(_funil_html(fn), unsafe_allow_html=True)
                st.caption(
                    f"Cada taxa é sobre a etapa anterior. Com pedido = aprovada ligada ao Salesforce pelo número do pedido "
                    f"({fn['com_pedido_confirmado']}) ou, na falta dele, pelo CPF/CNPJ ({fn['com_pedido'] - fn['com_pedido_confirmado']}, provável). "
                    f"Entregue = status Entregue no estoque ou fase Entregue no Salesforce. "
                    f"Fora do funil: {fn['outras']} proposta(s) canceladas, pendentes, em análise ou com erro. "
                    + ("" if not est.empty else "Estoque indisponível agora: só vale a fase do Salesforce para entregues."))

                _secao("💰 Mensalidade, prazo e franquia")
                base_op = st.radio("Considerar", ["Aprovadas", "Com pedido no Salesforce", "Todas as propostas"],
                                   horizontal=True, key="pb_sd_base")
                st_u = cr_p["status_final"].astype(str).str.upper().str.strip()
                if base_op == "Aprovadas":
                    dd = cr_p[st_u == "APROVADO"]
                elif base_op == "Com pedido no Salesforce":
                    dd = cr_p[cr_p["ligacao"].isin(["Pedido (confirmado)", "CPF/CNPJ (provável)"])]
                else:
                    dd = cr_p
                if dd.empty:
                    st.info("Nenhuma proposta nesse recorte.")
                else:
                    dd = dd.copy()
                    dd["_v"] = _num_br(dd["mensalidade"])
                    v = dd["_v"].dropna()
                    m1, m2, m3, m4 = st.columns(4)
                    m1.metric("Propostas", len(dd))
                    m2.metric("Mensalidade média", f"R$ {v.mean():,.0f}".replace(",", ".") if len(v) else "—")
                    m3.metric("Mediana", f"R$ {v.median():,.0f}".replace(",", ".") if len(v) else "—")
                    m4.metric("Menor – maior", f"{v.min():,.0f} – {v.max():,.0f}".replace(",", ".") if len(v) else "—")

                    def _dist(col, sufixo):
                        g = dd.assign(_c=dd[col].astype(str).str.strip().replace("", "(vazio)"))
                        t = g.groupby("_c").agg(qtd=("_c", "size"), media=("_v", "mean")).reset_index()
                        t["_o"] = pd.to_numeric(t["_c"], errors="coerce")
                        t = t.sort_values(["_o", "_c"]).drop(columns="_o")
                        t["pct"] = t["qtd"].map(lambda x: f"{x / len(dd) * 100:.0f}%")
                        t["media"] = t["media"].map(lambda x: f"R$ {x:,.0f}".replace(",", ".") if pd.notna(x) else "—")
                        t["_c"] = t["_c"].map(lambda x: f"{x}{sufixo}" if x != "(vazio)" else x)
                        return t

                    d1, d2 = st.columns(2)
                    with d1:
                        st.markdown("**Prazo**")
                        tp = _dist("prazo", " meses")
                        st.bar_chart(tp.set_index("_c")["qtd"], color=AZUL, height=200, sort=False)
                        st.dataframe(tp.rename(columns={"_c": "Prazo", "qtd": "Propostas", "pct": "%",
                                                        "media": "Mensalidade média"}),
                                     use_container_width=True, hide_index=True)
                    with d2:
                        st.markdown("**Franquia (km)**")
                        tf = _dist("franquia", " km")
                        st.bar_chart(tf.set_index("_c")["qtd"], color=DOURADO, height=200, sort=False)
                        st.dataframe(tf.rename(columns={"_c": "Franquia", "qtd": "Propostas", "pct": "%",
                                                        "media": "Mensalidade média"}),
                                     use_container_width=True, hide_index=True)
                    st.markdown("**Faixas de mensalidade (R$)**")
                    fx = _faixas_mensalidade(dd["_v"])
                    if len(fx):
                        st.bar_chart(fx, color=VERDE, height=220, sort=False)
                    with st.expander("Por modelo"):
                        tm = _dist("modelo", "")
                        st.dataframe(tm.rename(columns={"_c": "Modelo", "qtd": "Propostas", "pct": "%",
                                                        "media": "Mensalidade média"}),
                                     use_container_width=True, hide_index=True)
                    st.caption("Mensalidade, prazo e franquia vêm do relatório do Sign & Drive. "
                               "Propostas sem valor de mensalidade ficam fora da média.")

    # ── CONCILIAÇÃO ───────────────────────────────────────────────────────────
    with abas[3]:
        if sf.empty:
            st.info("Carregue a base do Salesforce para ver a conciliação.")
        else:
            (ini, fim), _ = periodos(st.session_state.get("pb_ref", _hoje()))
            _secao(f"🔗 Salesforce x estoque — assinados em {_rotulo_periodo(ini, fim)}")
            conc = conciliar_sf_estoque(sf, est)
            d = _datas_sf(conc)
            cm = conc[(d >= ini) & (d <= fim)]
            if cm.empty:
                st.info("Nenhum contrato assinado no período.")
            else:
                cont = cm["situacao"].value_counts()
                cols = st.columns(5)
                for col, nome in zip(cols, ["Entregue", "Em andamento", "Parcialmente entregue",
                                            "Sem veículo no estoque", "Pedido inválido no Salesforce"]):
                    col.metric(nome, int(cont.get(nome, 0)))
                filtro = st.selectbox("Situação", ["Todas"] + sorted(cm["situacao"].unique()), key="pb_sit")
                tb = cm if filtro == "Todas" else cm[cm["situacao"] == filtro]
                mostrar = tb[["pedido", "fase", "fornecedor", "proprietario", "data_assinatura",
                              "qtd_veiculos", "situacao", "status_estoque", "data_entrega", "modelo"]].copy()
                mostrar["data_entrega"] = pd.to_datetime(mostrar["data_entrega"], errors="coerce").dt.strftime("%d/%m/%Y").fillna("")
                st.dataframe(mostrar, use_container_width=True, hide_index=True, height=420)

        if not sd.empty:
            _secao("🔗 Sign & Drive → Salesforce → estoque")
            st.markdown("<div class='pb-nota'>Liga pelo <b>número da proposta</b> (só os dígitos). Quando não acha, "
                        "tenta pelo <b>CPF/CNPJ</b> e marca como <b>provável</b>.</div>", unsafe_allow_html=True)
            cr = cruzar_signdrive(sd, sf, est)
            cont = cr["ligacao"].value_counts()
            cols = st.columns(4)
            for col, nome in zip(cols, ["Pedido (confirmado)", "CPF/CNPJ (provável)",
                                        "CPF/CNPJ (ambíguo)", "Sem pedido"]):
                col.metric(nome, int(cont.get(nome, 0)))
            f1, f2 = st.columns(2)
            with f1:
                fl = st.selectbox("Ligação", ["Todas"] + sorted(cr["ligacao"].unique()), key="pb_lig")
            with f2:
                fs = st.selectbox("Status da proposta", ["Todos"] + sorted(cr["status_final"].unique()), key="pb_stp")
            tb = cr
            if fl != "Todas":
                tb = tb[tb["ligacao"] == fl]
            if fs != "Todos":
                tb = tb[tb["status_final"] == fs]
            st.dataframe(tb, use_container_width=True, hide_index=True, height=380)

    # ── INCONSISTÊNCIAS ───────────────────────────────────────────────────────
    with abas[4]:
        if sf.empty and sd.empty:
            st.info("Nada carregado ainda.")
        if not sf.empty:
            _secao("Salesforce — pedidos")
            inv = sf[sf["pedido_valido"] != "1"]
            a, b, c = st.columns(3)
            a.metric("Linhas na base", len(sf))
            b.metric("Pedido vazio/inválido", len(inv))
            rep = sf[(sf["pedido_valido"] == "1") & sf["pedido"].duplicated(keep=False)]
            c.metric("Pedidos repetidos (linhas)", len(rep))
            if len(inv):
                st.caption("Pedido com mais de 9 dígitos (parece CPF/CNPJ digitado no campo) ou em branco, por fornecedor:")
                st.dataframe(inv.groupby("fornecedor").size().reset_index(name="linhas")
                             .sort_values("linhas", ascending=False),
                             use_container_width=True, hide_index=True)
            if len(rep):
                st.caption("Mesmo número de pedido em mais de uma linha:")
                st.dataframe(rep.sort_values("pedido")[["pedido", "fase", "fornecedor", "proprietario",
                                                        "data_assinatura", "qtd_veiculos"]],
                             use_container_width=True, hide_index=True, height=260)
        if not sd.empty:
            _secao("Sign & Drive — propostas")
            a, b = st.columns(2)
            a.metric("Propostas na base", len(sd))
            b.metric("Sem CPF/CNPJ", int((sd["doc_hash"] == "").sum()))

    # ── UPLOAD ────────────────────────────────────────────────────────────────
    if pode_editar:
        with abas[5]:
            _tela_upload(sf, sd, aviso)


def _ler_upload(arq) -> pd.DataFrame:
    nome = arq.name.lower()
    if nome.endswith((".xlsx", ".xlsm", ".xls")):
        return pd.read_excel(arq, dtype=str)
    raw = arq.getvalue()
    txt = None
    for enc in ("utf-8-sig", "latin-1"):
        try:
            txt = raw.decode(enc)
            break
        except Exception:
            continue
    if txt is None:
        raise ValueError("não consegui ler o texto do arquivo")
    cab = txt.split("\n", 1)[0]
    sep = ";" if cab.count(";") >= cab.count(",") else ","
    return pd.read_csv(io.StringIO(txt), sep=sep, dtype=str)


def _bloco_upload(titulo, ajuda, chave, processar, aba, atual, mesclar=None):
    st.markdown(f"**{titulo}**")
    st.caption(ajuda)
    arq = st.file_uploader("Arquivo", type=["xlsx", "xls", "csv"], key=f"pb_up_{chave}",
                           label_visibility="collapsed")
    if not arq:
        return
    try:
        bruto = _ler_upload(arq)
    except Exception as e:
        st.error(f"Erro ao ler o arquivo: {e}")
        return
    norm, erros, avisos = processar(bruto)
    if erros:
        for e in erros:
            st.error(e)
        return

    m1, m2 = st.columns(2)
    m1.metric("Linhas lidas", len(norm))
    if chave == "sf":
        d = pd.to_datetime(norm["data_assinatura"], errors="coerce")
        if d.notna().any():
            m2.metric("Assinaturas de", f"{d.min():%d/%m/%Y} a {d.max():%d/%m/%Y}")
    else:
        d = pd.to_datetime(norm["data_proposta"], errors="coerce")
        if d.notna().any():
            m2.metric("Propostas de", f"{d.min():%d/%m/%Y} a {d.max():%d/%m/%Y}")
    for a in avisos:
        st.warning(a)
    with st.expander("👀 Prévia do que será guardado (sem nome, e-mail ou telefone)"):
        st.dataframe(norm.head(10), use_container_width=True, hide_index=True)

    if mesclar is not None:
        st.caption("Modo: **acumula** — propostas novas entram e as que já existem são atualizadas.")
    else:
        st.caption("Modo: **substitui** — a base anterior é trocada por este arquivo (use o export completo).")

    if st.button(f"💾 Gravar {titulo}", type="primary", key=f"pb_gravar_{chave}", use_container_width=True):
        final = mesclar(atual, norm) if mesclar is not None else norm
        try:
            with st.spinner("Gravando no Google Sheets..."):
                _gravar_aba(aba, final)
            _registrar_log(aba, len(norm), "acumula" if mesclar else "substitui")
            st.session_state.pop(f"pb_{chave}", None)
            st.success(f"✅ {len(norm)} linha(s) processadas; base com {len(final)} linha(s).")
            st.rerun()
        except Exception as e:
            st.session_state[f"pb_{chave}"] = final
            st.error(f"{_msg_acesso(e)} Detalhe: {e}")
            st.warning("Os dados ficaram só nesta sessão (somem ao atualizar a página).")


def _tela_upload(sf, sd, aviso):
    _secao("📤 Anexar bases")
    _aviso_sem_planilha()
    _bloco_upload(
        "Salesforce", "Export completo do Salesforce (.xlsx). Substitui a base anterior.",
        "sf", processar_salesforce, ABA_SF, sf)
    st.divider()
    _bloco_upload(
        "Sign & Drive", "Relatório do Sign & Drive (.csv). Acumula com o que já foi anexado antes.",
        "sd", processar_signdrive, ABA_SD, sd, mesclar=mesclar_signdrive)

    st.divider()
    st.caption(f"Base atual — Salesforce: {len(sf)} linha(s) · Sign & Drive: {len(sd)} proposta(s).")