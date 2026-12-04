"""Front-end web (Flask) do Sistema de Gestão de Estoque.

Executar na raiz do projeto:

    python -m src.web            (abre em http://127.0.0.1:5000)

As telas são geradas a partir da tabela MENUS de src/main.py: cada opção do
menu de terminal vira uma página com formulário. Assim o terminal e o site
usam as MESMAS funções dos módulos (produtos, movimentacoes, ...), os mesmos
campos e as mesmas permissões por perfil. Uma opção nova em MENUS aparece no
site sem alterar este arquivo.

Segurança:
- Sessão assinada (defina SECRET_KEY no ambiente; sem ela, uma chave aleatória
  é gerada a cada início e as sessões antigas deixam de valer).
- Token CSRF em todo POST (Flask-WTF CSRFProtect).
- Perfil conferido no servidor em cada requisição (funcionário desativado perde
  o acesso na hora); o menu escondido não substitui a verificação.
- Bloqueio temporário do login após várias falhas seguidas.
- Cabeçalhos de segurança (CSP restritiva, sem scripts inline).
"""

import csv
import io
import os
import re
import secrets
import time
import unicodedata
from datetime import datetime

from flask import (
    Flask,
    Response,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFError, CSRFProtect

try:
    from src import (
        auditoria,
        autenticacao,
        banco,
        categorias,
        funcionarios,
        main,
        produtos,
        relatorios,
    )
except ImportError:  # quando executado de dentro da pasta src
    import auditoria
    import autenticacao
    import banco
    import categorias
    import funcionarios
    import main
    import produtos
    import relatorios

BLOQUEIO_SEGUNDOS = 60
ENDPOINTS_PUBLICOS = ("entrar", "primeiro_acesso")


def _agora():
    """Relógio do bloqueio de login (os testes substituem esta função)."""
    return time.time()


# --------------------------------------------------------------------------
# Banco, auditoria e menus
# --------------------------------------------------------------------------

def _conexao():
    """Conexão da requisição atual (aberta na 1ª vez, fechada ao final)."""
    if "conexao" not in g:
        g.conexao = banco.conectar(current_app.config["CAMINHO_BANCO"])
    return g.conexao


def _auditar(usuario, acao, entidade=None, entidade_id=None, detalhes=None):
    """Registra na auditoria sem derrubar a requisição se algo falhar."""
    try:
        auditoria.registrar_evento(
            usuario["id"] if usuario else None,
            acao, entidade, entidade_id, detalhes,
            conexao=_conexao(),
        )
    except Exception:  # a ação principal já foi concluída
        current_app.logger.warning("Falha ao registrar auditoria", exc_info=True)


def _auditar_item(usuario, item, valores, resultado):
    """Mesma regra de src/main.py: detalhes sem senha e id da entidade."""
    acao, entidade = item.auditoria
    detalhes = {
        param: valor
        for (param, _, tipo), valor in zip(item.campos, valores)
        if tipo not in ("senha", "@usuario") and valor is not None
    }
    entidade_id = None
    if isinstance(resultado, int) and not isinstance(resultado, bool):
        entidade_id = resultado
    elif (item.campos and isinstance(valores[0], int)
          and (item.campos[0][0] == "id" or item.campos[0][0].endswith("_id"))):
        entidade_id = valores[0]
    _auditar(usuario, acao, entidade, entidade_id, detalhes)


def _menus_visiveis(perfil):
    """[(indice_do_grupo, titulo, [(indice_do_item, item), ...]), ...]."""
    grupos = []
    for gi, (titulo, itens) in enumerate(main.MENUS):
        permitidos = [(ii, item) for ii, item in enumerate(itens) if perfil in item.perfis]
        if permitidos:
            grupos.append((gi, titulo, permitidos))
    return grupos


ATALHOS = ("Registrar entrada", "Registrar saída", "Cadastrar produto")


def _atalhos(perfil):
    """Ações mais usadas que o perfil pode executar: [(rotulo, gi, ii)]."""
    encontrados = []
    for rotulo in ATALHOS:
        for gi, _, itens in _menus_visiveis(perfil):
            for ii, item in itens:
                if item.rotulo == rotulo:
                    encontrados.append((rotulo, gi, ii))
    return encontrados


def _localizar(gi, ii):
    try:
        titulo, itens = main.MENUS[gi]
        return titulo, itens[ii]
    except IndexError:
        abort(404)


# Funções de menu que ganham uma página própria (mais rica que a tabela genérica).
PAGINAS_PROPRIAS = {"listar_categorias": "categorias"}

# Função de edição de cada cadastro: vira o botão "Editar" nas listagens.
FUNCAO_DE_EDICAO = {
    "categorias": "editar_categoria",
    "produtos": "editar_produto",
    "fornecedores": "editar_fornecedor",
    "funcionarios": "editar_funcionario",
}


def _achar_item(funcao):
    """(gi, ii, item, titulo do grupo) da opção de menu com esta função, ou None."""
    for gi, (titulo, itens) in enumerate(main.MENUS):
        for ii, item in enumerate(itens):
            if item.funcao == funcao:
                return gi, ii, item, titulo
    return None


def _url_da_acao(funcao, perfil, **parametros):
    """Endereço da opção de menu, ou None se o perfil não pode usá-la."""
    achado = _achar_item(funcao)
    if achado is None or perfil not in achado[2].perfis:
        return None
    return url_for("operacao", gi=achado[0], ii=achado[1], **parametros)


def _href_do_item(gi, ii, item):
    endpoint = PAGINAS_PROPRIAS.get(item.funcao)
    return url_for(endpoint) if endpoint else url_for("operacao", gi=gi, ii=ii)


def _produto_com_nivel(produto):
    """Produto (dict de produtos.py) com o medidor e a situação já calculados."""
    nivel = _nivel(produto["estoque_atual"], produto["estoque_minimo"])
    rotulo = {"ok": "Em dia", "baixo": "Baixo", "zero": "Sem estoque"}[nivel["classe"]]
    return {**produto, "nivel": nivel, "situacao": rotulo,
            "valor_total": produto["preco"] * produto["estoque_atual"]}


# --------------------------------------------------------------------------
# Campos do formulário e resultado
# --------------------------------------------------------------------------

def _campos_visiveis(item):
    """Campos que o usuário preenche, com tudo que o template precisa."""
    campos = []
    for param, pergunta, tipo in item.campos:
        if tipo == "@usuario":
            continue
        base = tipo.rstrip("?")
        rotulo = pergunta.strip().rstrip(":").strip()
        if rotulo.endswith("(opcional)"):                 # o template já avisa
            rotulo = rotulo[:-len("(opcional)")].rstrip()
        if base == "perfil":
            rotulo = rotulo.split(" (")[0]
        campos.append({
            "nome": param,
            "rotulo": rotulo,
            "tipo": base,
            "opcional": tipo.endswith("?"),
        })
    return campos


# --------------------------------------------------------------------------
# Listas de escolha (em vez de digitar IDs)
# --------------------------------------------------------------------------

def _tabela_do_campo(item, nome):
    """Qual cadastro alimenta o campo (None se o campo não é um ID)."""
    if nome == "id":
        return {"produtos": "produtos", "fornecedores": "fornecedores",
                "funcionarios": "funcionarios", "categorias": "categorias"}.get(item.modulo)
    return {"produto_id": "produtos", "categoria_id": "categorias",
            "fornecedor_id": "fornecedores", "funcionario_id": "funcionarios"}.get(nome)


_NOME_NO_SINGULAR = {"produtos": "Produto", "fornecedores": "Fornecedor",
                     "funcionarios": "Funcionário", "categorias": "Categoria"}


def _rotulo_da_lista(item, campo):
    """'ID do produto' -> 'Produto' (o usuário escolhe na lista, não digita o ID)."""
    if campo["nome"] == "id":
        return _NOME_NO_SINGULAR[_tabela_do_campo(item, "id")]
    partes = campo["rotulo"].split("(ID)")
    rotulo = "".join(p.rstrip() for p in partes[:-1]) + partes[-1]
    rotulo = re.sub(r"^ID d[oa] ", "", rotulo)
    return rotulo[:1].upper() + rotulo[1:]


def _filtro_de_situacao(item):
    """'ativo', 'inativo' ou None (todos), conforme o que a ação aceita."""
    if item.funcao.startswith("reativar"):
        return "inativo"
    if item.funcao.startswith(("desativar", "registrar_")):
        return "ativo"
    return None


_CONSULTAS_DE_OPCOES = {
    "produtos": ("SELECT id, codigo, nome, estoque_atual, ativo FROM produtos "
                 "ORDER BY nome COLLATE NOCASE"),
    "fornecedores": "SELECT id, nome, cnpj, ativo FROM fornecedores ORDER BY nome COLLATE NOCASE",
    "funcionarios": ("SELECT id, nome, login, perfil, ativo FROM funcionarios "
                     "ORDER BY nome COLLATE NOCASE"),
    "categorias": "SELECT id, nome FROM categorias ORDER BY nome COLLATE NOCASE",
}


def _rotulo_da_opcao(tabela, linha):
    if tabela == "produtos":
        return f"{linha['codigo']} — {linha['nome']} (estoque {linha['estoque_atual']})"
    if tabela == "fornecedores":
        return linha["nome"] + (f" ({linha['cnpj']})" if linha["cnpj"] else "")
    if tabela == "funcionarios":
        return f"{linha['nome']} ({linha['login']}, {linha['perfil'].lower()})"
    return linha["nome"]


def _opcoes(conexao, item, nome):
    """Lista [(id, texto)] para o campo, ou None se ele deve ser um campo livre."""
    tabela = _tabela_do_campo(item, nome)
    if tabela is None:
        return None
    situacao = _filtro_de_situacao(item)
    opcoes = []
    for linha in conexao.execute(_CONSULTAS_DE_OPCOES[tabela]).fetchall():
        ativo = linha["ativo"] if "ativo" in linha.keys() else 1
        if (situacao == "ativo" and not ativo) or (situacao == "inativo" and ativo):
            continue
        texto = _rotulo_da_opcao(tabela, linha)
        if not ativo and situacao is None:
            texto += " — inativo"
        opcoes.append((linha["id"], texto))
    return opcoes


def _ler_formulario(item, campos, formulario):
    """Converte o que foi digitado. Devolve (valores, erros_por_campo)."""
    erros = {}
    digitado = {}
    for campo in campos:
        bruto = formulario.get(campo["nome"], "")
        if campo["tipo"] != "senha":
            bruto = bruto.strip()
        if not bruto:
            if campo["opcional"]:
                digitado[campo["nome"]] = None
            else:
                erros[campo["nome"]] = "Campo obrigatório."
            continue
        try:
            digitado[campo["nome"]] = main._converter(bruto, campo["tipo"])
        except ValueError as erro:
            erros[campo["nome"]] = str(erro)

    valores = []
    for param, _, tipo in item.campos:
        valores.append(g.usuario["id"] if tipo == "@usuario" else digitado.get(param))
    return valores, erros


ROTULOS_DE_COLUNA = {
    "codigo": "Código", "descricao": "Descrição", "preco": "Preço",
    "situacao": "Situação", "funcionario": "Funcionário", "data_hora": "Data e hora",
    "estoque_atual": "Estoque", "estoque_minimo": "Mínimo", "valor_total": "Valor total",
    "quantidade": "Qtd.", "observacao": "Observação", "acao": "Ação",
    "id": "ID", "categoria_id": "ID categoria", "produto_id": "ID produto",
    "fornecedor_id": "ID fornecedor", "funcionario_id": "ID funcionário",
    "entidade_id": "ID registro",
}
COLUNAS_DE_DINHEIRO = ("preco", "valor")
SELOS_DE_SITUACAO = {"OK": "ok", "BAIXO": "baixo", "SEM ESTOQUE": "zero"}
SELOS_DE_TIPO = {"ENTRADA": "entrada", "SAIDA": "saida"}


def _moeda(valor):
    """1498.5 -> 'R$ 1.498,50' (formato brasileiro)."""
    try:
        texto = f"{float(valor):,.2f}"
    except (TypeError, ValueError):
        return "-"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def _data_hora(valor):
    """'2026-11-10 19:58:19' -> '10/11/2026 19:58' (devolve o original se não der)."""
    try:
        return datetime.fromisoformat(str(valor)).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(valor)


def _nivel(atual, minimo):
    """Dados do medidor de estoque: classe, % preenchido e % da marca do mínimo.

    A escala vai até o dobro do mínimo (ou o saldo, se maior), então o
    produto exatamente no mínimo fica com o preenchimento na marca.
    """
    escala = max(minimo * 2, atual, 1)
    if atual == 0:
        classe = "zero"
    elif atual < minimo:
        classe = "baixo"
    else:
        classe = "ok"
    return {
        "classe": classe,
        "preenchido": round(atual / escala * 100, 1),
        "marca": round(minimo / escala * 100, 1),
    }


def _e_numerica(coluna, valor):
    """Números de verdade (quantidades, valores) alinham à direita; ids e códigos não."""
    return (isinstance(valor, (int, float)) and not isinstance(valor, bool)
            and coluna not in ("id", "codigo") and not coluna.endswith("_id"))


def _formatar(valor):
    if valor is None:
        return "-"
    if isinstance(valor, float):
        return f"{valor:.2f}".replace(".", ",")
    return str(valor)


def _celula(coluna, valor, linha):
    """Uma célula da tabela: texto, classes e, se couber, selo ou medidor."""
    celula = {"texto": _formatar(valor), "classes": [], "selo": None, "nivel": None}
    if coluna.startswith(COLUNAS_DE_DINHEIRO) and isinstance(valor, (int, float)):
        celula["texto"] = _moeda(valor)
    elif coluna == "data_hora" and valor is not None:
        celula["texto"] = _data_hora(valor)
        celula["classes"].append("data")
    elif coluna == "situacao" and valor in SELOS_DE_SITUACAO:
        celula["selo"] = SELOS_DE_SITUACAO[valor]
        celula["texto"] = {"OK": "Em dia", "BAIXO": "Baixo", "SEM ESTOQUE": "Sem estoque"}[valor]
    elif coluna == "tipo" and valor in SELOS_DE_TIPO:
        celula["selo"] = SELOS_DE_TIPO[valor]
        celula["texto"] = "Entrada" if valor == "ENTRADA" else "Saída"
    elif coluna == "ativo" and isinstance(valor, (bool, int)):
        celula["selo"] = "ok" if valor else "inativo"
        celula["texto"] = "Ativo" if valor else "Inativo"
    elif (coluna == "estoque_atual" and isinstance(valor, int)
          and isinstance(linha.get("estoque_minimo"), int)):
        celula["nivel"] = _nivel(valor, linha["estoque_minimo"])

    if _e_numerica(coluna, valor):
        celula["classes"].append("num")
    if coluna == "codigo":
        celula["classes"].append("codigo")
    celula["classe"] = " ".join(celula["classes"])
    return celula


def _com_nome_da_categoria(resultado, conexao):
    """Troca a coluna categoria_id pelo nome da categoria (produtos e estoque)."""
    unico = isinstance(resultado, dict)
    linhas = [resultado] if unico else resultado
    if not isinstance(linhas, (list, tuple)) or not linhas:
        return resultado
    if not all(isinstance(linha, dict) and "categoria_id" in linha and "categoria" not in linha
               for linha in linhas):
        return resultado
    nomes = {r["id"]: r["nome"]
             for r in conexao.execute("SELECT id, nome FROM categorias").fetchall()}
    novas = []
    for linha in linhas:
        nova = {}
        for chave, valor in linha.items():
            if chave == "categoria_id":
                nova["categoria"] = nomes.get(valor, "-" if valor is None else f"ID {valor}")
            else:
                nova[chave] = valor
        novas.append(nova)
    return novas[0] if unico else novas


def _href_da_celula(chave, linha, ligacoes):
    """Para onde a célula leva, se ela for o nome de um produto ou de uma categoria."""
    if chave in ("nome", "produto") and "codigo" in linha and (
            "estoque_atual" in linha or chave == "produto"):
        pid = linha.get("id") if "estoque_atual" in linha else None
        pid = pid or ligacoes["produto_por_codigo"].get(linha["codigo"])
        return url_for("produto", pid=pid) if pid else None
    if chave == "categoria":
        cid = (linha.get("id") if "produtos" in linha
               else ligacoes["categoria_por_nome"].get(linha.get("categoria")))
        return url_for("categoria", cid=cid) if cid else None
    if (chave == "nome" and ligacoes["modulo"] == "categorias"
            and "descricao" in linha and linha.get("id")):
        return url_for("categoria", cid=linha["id"])
    return None


def _ligacoes(conexao, item, perfil):
    """O que a tabela precisa para virar links: ids por código e por nome, e o Editar."""
    return {
        "modulo": item.modulo,
        "perfil": perfil,
        "produto_por_codigo": {
            r["codigo"]: r["id"] for r in conexao.execute("SELECT id, codigo FROM produtos")},
        "categoria_por_nome": {
            r["nome"]: r["id"] for r in conexao.execute("SELECT id, nome FROM categorias")},
    }


def _preparar_resultado(resultado, ligacoes=None):
    """Transforma o retorno de uma função em algo que o template desenha."""
    if isinstance(resultado, bool):
        return {"tipo": "texto", "texto": "Operação concluída com sucesso."
                if resultado else "Operação não realizada."}
    if resultado is None:
        return {"tipo": "texto", "texto": "Operação concluída com sucesso."}
    if isinstance(resultado, int):
        return {"tipo": "texto", "texto": f"Concluído. ID: {resultado}"}
    if isinstance(resultado, str):
        return {"tipo": "texto", "texto": resultado}
    if isinstance(resultado, (list, tuple)):
        if not resultado:
            return {"tipo": "vazio", "texto": "Nenhum registro encontrado."}
        if isinstance(resultado[0], (str, int, float, type(None))):
            resultado = [resultado]                     # uma única linha (tupla)
        linhas = [main._como_dict(linha) for linha in resultado]
        colunas = []
        for linha in linhas:
            for coluna in linha:
                if coluna not in colunas:
                    colunas.append(coluna)
        tabela = {
            "tipo": "tabela",
            "colunas": [
                {"rotulo": ROTULOS_DE_COLUNA.get(c, c.replace("_", " ").capitalize()),
                 "numerica": any(_e_numerica(c, linha.get(c)) for linha in linhas)}
                for c in colunas
            ],
            "linhas": [[_celula(c, linha.get(c), linha) for c in colunas] for linha in linhas],
            "total": len(linhas),
        }
        if ligacoes:
            _ligar_tabela(tabela, colunas, linhas, ligacoes)
        return tabela
    pares = [(ROTULOS_DE_COLUNA.get(str(k), str(k).replace("_", " ").capitalize()),
              _formatar(v))
             for k, v in main._como_dict(resultado).items()]
    return {"tipo": "detalhes", "pares": pares}


def _ligar_tabela(tabela, colunas, linhas, ligacoes):
    """Põe links nos nomes e, quando o perfil pode, uma coluna "Editar"."""
    for linha, celulas in zip(linhas, tabela["linhas"]):
        for chave, celula in zip(colunas, celulas):
            celula["href"] = _href_da_celula(chave, linha, ligacoes)

    funcao = FUNCAO_DE_EDICAO.get(ligacoes["modulo"])
    if not funcao or "id" not in colunas:
        return
    urls = [_url_da_acao(funcao, ligacoes["perfil"], id=linha["id"]) for linha in linhas]
    if not any(urls):
        return
    tabela["colunas"].append({"rotulo": "", "numerica": False, "acao": True})
    for celulas, url in zip(tabela["linhas"], urls):
        celulas.append({"texto": "Editar", "href": url, "classe": "acao",
                        "classes": ["acao"], "selo": None, "nivel": None})


def _sem_acento(texto):
    base = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in base if not unicodedata.combining(c))


def _celula_csv(valor):
    """Valor pronto para planilha: vírgula decimal e proteção contra fórmulas."""
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if isinstance(valor, float):
        return f"{valor:.2f}".replace(".", ",")
    if isinstance(valor, int):
        return str(valor)
    texto = str(valor)
    if texto[:1] in ("=", "+", "-", "@", "\t", "\r"):
        texto = "'" + texto      # o Excel não executa o texto como fórmula
    return texto


def _gerar_csv(resultado):
    """CSV com ';' (padrão do Excel em português) e BOM UTF-8 (acentos corretos)."""
    linhas = [main._como_dict(linha) for linha in resultado]
    colunas = []
    for linha in linhas:
        for coluna in linha:
            if coluna not in colunas:
                colunas.append(coluna)
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow([ROTULOS_DE_COLUNA.get(c, c.replace("_", " ").capitalize())
                       for c in colunas])
    for linha in linhas:
        escritor.writerow([_celula_csv(linha.get(c)) for c in colunas])
    return "\ufeff" + saida.getvalue()


def _produtos_para_repor(conexao, limite=8):
    """Produtos sem estoque ou abaixo do mínimo, os zerados primeiro."""
    itens = [
        {**item, "nivel": _nivel(item["estoque_atual"], item["estoque_minimo"])}
        for item in relatorios.relatorio_estoque(conexao=conexao)
        if item["situacao"] != "OK"
    ]
    itens.sort(key=lambda i: (i["estoque_atual"] > 0, i["estoque_atual"] - i["estoque_minimo"]))
    return itens[:limite], len(itens)


def _movimentacao_para_tela(m):
    """Uma movimentação (de relatorios.py) com data legível e selo de tipo."""
    entrada = m["tipo"] == "ENTRADA"
    return {**m, "data": _data_hora(m["data_hora"]),
            "selo": "entrada" if entrada else "saida",
            "tipo_texto": "Entrada" if entrada else "Saída",
            "sinal": "+" if entrada else "−"}


def _com_barras(resumo):
    """Acrescenta a largura (0 a 100) da barra de valor de cada categoria."""
    maior = max((c["valor_total"] for c in resumo), default=0) or 1
    return [{**c, "barra": round(c["valor_total"] / maior * 100, 1)} for c in resumo]


def _mensagem_sucesso(resultado):
    if isinstance(resultado, dict) and "diferenca" in resultado:
        d = resultado["diferenca"]
        if d == 0:
            return "A contagem confere com o sistema: nenhum ajuste necessário."
        return (f"Estoque ajustado de {resultado['saldo_anterior']} para "
                f"{resultado['saldo_novo']} ({d:+d}).")
    if isinstance(resultado, int) and not isinstance(resultado, bool):
        return f"Operação concluída. ID: {resultado}"
    if isinstance(resultado, dict) and "id" in resultado:
        return f"Operação concluída. ID: {resultado['id']}"
    return "Operação concluída com sucesso."


# --------------------------------------------------------------------------
# Aplicação
# --------------------------------------------------------------------------

def criar_app(caminho_banco=None, config=None):
    """Cria a aplicação. `caminho_banco=None` usa o banco padrão do projeto."""
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        CAMINHO_BANCO=caminho_banco,
        MAX_TENTATIVAS_LOGIN=main.MAX_TENTATIVAS_LOGIN,
    )
    if config:
        app.config.update(config)

    # Token CSRF em todo POST (o template usa csrf_token(), registrado pelo Flask-WTF).
    CSRFProtect(app)

    app.extensions["falhas_login"] = {}   # login -> {"conta": int, "ate": float}

    inicial = banco.conectar(app.config["CAMINHO_BANCO"])
    try:
        banco.criar_tabelas(inicial)
    finally:
        banco.fechar_conexao(inicial)

    # ---------- infraestrutura ----------

    app.jinja_env.filters["moeda"] = _moeda

    @app.context_processor
    def contexto():
        usuario = g.get("usuario")
        return {
            "usuario": usuario,
            "menu": _menus_visiveis(usuario["perfil"]) if usuario else [],
            "href_item": _href_do_item,
        }

    @app.teardown_appcontext
    def fechar_conexao(_erro):
        conexao = g.pop("conexao", None)
        if conexao is not None:
            banco.fechar_conexao(conexao)

    @app.after_request
    def cabecalhos_de_seguranca(resposta):
        resposta.headers.setdefault("X-Content-Type-Options", "nosniff")
        resposta.headers.setdefault("X-Frame-Options", "DENY")
        resposta.headers.setdefault("Referrer-Policy", "same-origin")
        resposta.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; form-action 'self'",
        )
        resposta.headers.setdefault("Cache-Control", "no-store")
        return resposta

    @app.before_request
    def proteger_e_autenticar():
        g.usuario = None
        if request.endpoint in (None, "static"):
            return None

        conexao = _conexao()
        total = conexao.execute("SELECT COUNT(*) FROM funcionarios").fetchone()[0]
        if total == 0:
            if request.endpoint != "primeiro_acesso":
                return redirect(url_for("primeiro_acesso"))
            return None

        usuario_id = session.get("usuario_id")
        if usuario_id is not None:
            atual = funcionarios.buscar_funcionario(usuario_id, conexao=conexao)
            if atual and atual["ativo"]:
                g.usuario = atual
            else:
                session.clear()
        if g.usuario is None and request.endpoint not in ENDPOINTS_PUBLICOS:
            return redirect(url_for("entrar"))
        return None

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    def pagina_de_erro(erro):
        mensagens = {
            400: erro.description if erro.description else "Requisição inválida.",
            403: "Você não tem permissão para acessar esta página.",
            404: "Página não encontrada.",
        }
        return render_template(
            "erro.html", codigo=erro.code, mensagem=mensagens[erro.code]
        ), erro.code

    @app.errorhandler(CSRFError)
    def token_csrf_invalido(_erro):
        return render_template(
            "erro.html", codigo=400,
            mensagem="Sessão expirada ou formulário inválido. Recarregue a página.",
        ), 400

    # ---------- primeiro acesso e login ----------

    @app.route("/primeiro-acesso", methods=["GET", "POST"])
    def primeiro_acesso():
        conexao = _conexao()
        if conexao.execute("SELECT COUNT(*) FROM funcionarios").fetchone()[0]:
            return redirect(url_for("entrar"))

        valores = {"nome": "", "login": ""}
        if request.method == "POST":
            valores = {c: request.form.get(c, "").strip() for c in ("nome", "login")}
            senha = request.form.get("senha", "")
            if senha != request.form.get("confirmacao", ""):
                flash("As senhas não conferem.", "erro")
            else:
                try:
                    funcionarios.cadastrar_funcionario(
                        valores["nome"], valores["login"], senha,
                        autenticacao.ADMIN, conexao=conexao,
                    )
                except ValueError as erro:
                    flash(str(erro), "erro")
                else:
                    _auditar(None, auditoria.CADASTRO, "funcionario", None, {
                        "login": valores["login"], "perfil": autenticacao.ADMIN,
                        "origem": "primeiro acesso",
                    })
                    flash("Administrador criado. Entre com o login e a senha cadastrados.", "ok")
                    return redirect(url_for("entrar"))
        return render_template("primeiro_acesso.html", valores=valores)

    @app.route("/entrar", methods=["GET", "POST"])
    def entrar():
        if g.usuario:
            return redirect(url_for("inicio"))

        login = ""
        if request.method == "POST":
            login = request.form.get("login", "").strip()
            chave = autenticacao.normalizar_login(login)
            falhas = app.extensions["falhas_login"].get(chave, {"conta": 0, "ate": 0})

            if falhas["ate"] > _agora():
                restante = int(falhas["ate"] - _agora()) + 1
                flash(f"Muitas tentativas. Aguarde {restante} s para tentar de novo.", "erro")
                return render_template("entrar.html", login=login), 429

            usuario = autenticacao.login(
                login, request.form.get("senha", ""), conexao=_conexao()
            )
            if usuario:
                app.extensions["falhas_login"].pop(chave, None)
                session.clear()
                session["usuario_id"] = usuario["id"]
                _auditar(usuario, auditoria.LOGIN)
                return redirect(url_for("inicio"))

            falhas["conta"] += 1
            if falhas["conta"] >= app.config["MAX_TENTATIVAS_LOGIN"]:
                falhas = {"conta": 0, "ate": _agora() + BLOQUEIO_SEGUNDOS}
            app.extensions["falhas_login"][chave] = falhas
            _auditar(None, auditoria.LOGIN_FALHA, detalhes=f"login={login}")
            flash(autenticacao.MENSAGEM_LOGIN_INVALIDO, "erro")
            return render_template("entrar.html", login=login), 401
        return render_template("entrar.html", login=login)

    @app.post("/sair")
    def sair():
        _auditar(g.usuario, auditoria.LOGOUT)
        session.clear()
        flash("Você saiu do sistema.", "ok")
        return redirect(url_for("entrar"))

    # ---------- páginas do sistema ----------

    @app.get("/")
    def inicio():
        conexao = _conexao()
        repor, total_repor = _produtos_para_repor(conexao)
        por_categoria = relatorios.resumo_por_categoria(conexao=conexao)
        return render_template(
            "inicio.html",
            indicadores=relatorios.indicadores_gerais(conexao=conexao),
            repor=repor,
            total_repor=total_repor,
            atalhos=_atalhos(g.usuario["perfil"]),
            recentes=[_movimentacao_para_tela(m)
                      for m in relatorios.movimentacoes_recentes(8, conexao=conexao)],
            por_categoria=_com_barras(por_categoria),
            url_historico=_url_da_acao("listar_movimentacoes", g.usuario["perfil"]),
        )

    @app.get("/categorias", endpoint="categorias")
    def categorias_pagina():
        achado = _achar_item("listar_categorias")
        resumo = relatorios.resumo_por_categoria(conexao=_conexao())
        perfil = g.usuario["perfil"]
        return render_template(
            "categorias.html",
            categorias=_com_barras(resumo),
            item=achado[2], grupo=achado[3],
            url_nova=_url_da_acao("cadastrar_categoria", perfil),
        )

    @app.get("/categorias/<int:cid>")
    def categoria(cid):
        dados = categorias.buscar_categoria(cid)
        if dados is None:
            abort(404)
        perfil = g.usuario["perfil"]
        lista = [_produto_com_nivel(p)
                 for p in produtos.listar_produtos(incluir_inativos=True, categoria_id=cid)]
        ativos = [p for p in lista if p["ativo"]]
        achado = _achar_item("listar_categorias")
        return render_template(
            "categoria.html",
            categoria=dados, produtos=lista, item=achado[2], grupo=achado[3],
            resumo={
                "produtos": len(ativos),
                "unidades": sum(p["estoque_atual"] for p in ativos),
                "valor": sum(p["valor_total"] for p in ativos),
                "alertas": sum(1 for p in ativos if p["nivel"]["classe"] != "ok"),
            },
            url_editar=_url_da_acao("editar_categoria", perfil, id=cid),
            url_novo_produto=_url_da_acao("cadastrar_produto", perfil, categoria_id=cid),
        )

    @app.get("/produtos/<int:pid>")
    def produto(pid):
        dados = produtos.buscar_produto(pid)
        if dados is None:
            abort(404)
        perfil = g.usuario["perfil"]
        cat = categorias.buscar_categoria(dados["categoria_id"])
        historico = relatorios.movimentacoes_por_produto(pid, conexao=_conexao())
        entradas = sum(m["quantidade"] for m in historico if m["tipo"] == "ENTRADA")
        saidas = sum(m["quantidade"] for m in historico if m["tipo"] == "SAIDA")
        achado = _achar_item("listar_produtos")
        return render_template(
            "produto.html",
            produto=_produto_com_nivel(dados), categoria=cat,
            item=achado[2], grupo=achado[3],
            historico=[_movimentacao_para_tela(m) for m in historico[:15]],
            total_historico=len(historico), entradas=entradas, saidas=saidas,
            url_entrada=_url_da_acao("registrar_entrada", perfil, produto_id=pid)
            if dados["ativo"] else None,
            url_saida=_url_da_acao("registrar_saida", perfil, produto_id=pid)
            if dados["ativo"] else None,
            url_ajuste=_url_da_acao("registrar_ajuste", perfil, produto_id=pid)
            if dados["ativo"] else None,
            url_editar=_url_da_acao("editar_produto", perfil, id=pid),
            url_situacao=_url_da_acao(
                "desativar_produto" if dados["ativo"] else "reativar_produto", perfil, id=pid),
            url_historico=_url_da_acao("movimentacoes_por_produto", perfil, produto_id=pid),
        )

    @app.route("/m/<int:gi>/<int:ii>", methods=["GET", "POST"])
    def operacao(gi, ii):
        titulo, item = _localizar(gi, ii)
        if g.usuario["perfil"] not in item.perfis:
            abort(403)

        campos = _campos_visiveis(item)
        for campo in campos:
            if campo["tipo"] == "int":
                campo["opcoes"] = _opcoes(_conexao(), item, campo["nome"])
                if campo["opcoes"] is not None:
                    campo["rotulo"] = _rotulo_da_lista(item, campo)
        contexto_base = {"item": item, "grupo": titulo, "campos": campos,
                         "valores": {}, "erros": {}, "resultado": None,
                         "gi": gi, "ii": ii, "url_csv": None}

        if request.method == "GET":
            # Consultas sem filtros (listagens, relatórios) abrem direto.
            if not campos and item.auditoria is None:
                return _executar(item, campos, contexto_base, {})
            contexto_base["valores"] = request.args.to_dict()   # ex.: ?id=3
            return render_template("operacao.html", **contexto_base)

        return _executar(item, campos, contexto_base, request.form)

    @app.route("/m/<int:gi>/<int:ii>/csv")
    def exportar_csv(gi, ii):
        """Baixa em CSV o resultado de uma consulta (a mesma tabela da tela)."""
        _, item = _localizar(gi, ii)
        if g.usuario["perfil"] not in item.perfis or item.auditoria is not None:
            abort(403)
        campos = _campos_visiveis(item)
        valores, erros = _ler_formulario(item, campos, request.args)
        if erros:
            abort(400)
        try:
            resultado = main._chamar(item.modulo, item.funcao, valores, _conexao())
        except Exception:
            abort(400)
        if not isinstance(resultado, (list, tuple)):
            abort(404)
        conteudo = _gerar_csv(_com_nome_da_categoria(resultado, _conexao()))
        nome = re.sub(r"[^a-z0-9]+", "-", _sem_acento(item.rotulo).lower()).strip("-")
        arquivo = f"{nome}-{datetime.now():%Y-%m-%d}.csv"
        return Response(
            conteudo, mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{arquivo}"'},
        )

    def _executar(item, campos, contexto_base, formulario):
        valores, erros = _ler_formulario(item, campos, formulario)
        digitado = {k: v for k, v in formulario.items()
                    if k not in ("csrf_token",) and
                    not any(c["nome"] == k and c["tipo"] == "senha" for c in campos)}
        contexto_base.update(valores=digitado, erros=erros)
        if erros:
            return render_template("operacao.html", **contexto_base), 400

        try:
            resultado = main._chamar(item.modulo, item.funcao, valores, _conexao())
        except Exception as erro:
            contexto_base["erro"] = main._mensagem_de_erro(erro)
            status = 400 if isinstance(erro, ValueError) else 500
            return render_template("operacao.html", **contexto_base), status

        if item.auditoria:
            _auditar_item(g.usuario, item, valores, resultado)
            # Redireciona para evitar reenvio do formulário ao recarregar.
            flash(_mensagem_sucesso(resultado), "ok")
            return redirect(request.path)

        contexto_base["resultado"] = _preparar_resultado(
            _com_nome_da_categoria(resultado, _conexao()),
            _ligacoes(_conexao(), item, g.usuario["perfil"]))
        if isinstance(resultado, (list, tuple)) and resultado:
            parametros = {c["nome"]: formulario.get(c["nome"], "").strip()
                          for c in campos if formulario.get(c["nome"], "").strip()}
            contexto_base["url_csv"] = url_for(
                "exportar_csv", gi=contexto_base["gi"], ii=contexto_base["ii"], **parametros)
        return render_template("operacao.html", **contexto_base)

    return app


def main_web():
    """Ponto de entrada: python -m src.web"""
    criar_app().run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))


if __name__ == "__main__":
    main_web()
