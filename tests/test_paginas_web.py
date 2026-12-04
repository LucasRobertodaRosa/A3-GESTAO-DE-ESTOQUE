"""Testes das páginas de categorias e de produto (src/web.py).

Mesmo esquema de tests/test_web.py: test_client do Flask e banco temporário.
Rodar na raiz do projeto:  python -m pytest tests/test_paginas_web.py
"""

from tests.test_web import SENHA, BaseWeb, _url_da_opcao


class BasePaginas(BaseWeb):
    """Dois cadastros prontos: Informática (com um produto) e Limpeza (vazia)."""

    def setUp(self):
        super().setUp()
        self._entrar()
        self._post(_url_da_opcao("Cadastrar categoria"), nome="Informática", descricao="Teclados e cabos")
        self._post(_url_da_opcao("Cadastrar categoria"), nome="Limpeza", descricao="")
        self._post(
            _url_da_opcao("Cadastrar produto"), codigo="TEC-01", nome="Teclado USB",
            preco="99,90", estoque_minimo="5", categoria_id="1",
        )
        self._post(_url_da_opcao("Registrar entrada"), produto_id="1", quantidade="3", fornecedor_id="")

    def _como(self, login, perfil):
        self._criar_funcionario(login, perfil)
        cliente = self.app.test_client()
        self._post("/entrar", cliente=cliente, login=login, senha=SENHA)
        return cliente


class TestCategorias(BasePaginas):
    def test_listar_categorias_no_menu_leva_a_pagina_de_categorias(self):
        painel = self._html(self.cliente.get("/"))

        self.assertIn('href="/categorias"', painel)

    def test_pagina_mostra_cada_categoria_com_seus_numeros(self):
        pagina = self._html(self.cliente.get("/categorias"))

        self.assertIn("Informática", pagina)
        self.assertIn("Teclados e cabos", pagina)
        self.assertIn("R$ 299,70", pagina)                       # 3 x 99,90
        self.assertIn("1 produto precisa de reposição", pagina)  # 3 em estoque, mínimo 5
        self.assertIn("Sem produtos", pagina)                    # Limpeza
        self.assertIn('href="/categorias/1"', pagina)

    def test_clicar_na_categoria_mostra_os_produtos_dela(self):
        pagina = self._html(self.cliente.get("/categorias/1"))

        self.assertIn("Teclado USB", pagina)
        self.assertIn('href="/produtos/1"', pagina)
        self.assertIn("Cadastrar produto aqui", pagina)
        self.assertIn("Editar categoria", pagina)

    def test_categoria_sem_produtos_diz_isso_e_convida_a_cadastrar(self):
        pagina = self._html(self.cliente.get("/categorias/2"))

        self.assertIn("Nenhum produto nesta categoria.", pagina)
        self.assertIn("Cadastrar o primeiro produto", pagina)

    def test_cadastrar_produto_aqui_ja_vem_com_a_categoria_escolhida(self):
        pagina = self._html(self.cliente.get("/categorias/1"))
        link = pagina.split('href="')[[i for i, t in enumerate(pagina.split('href="'))
                                       if "Cadastrar produto aqui" in t][0]].split('"')[0]

        formulario = self._html(self.cliente.get(link.replace("&amp;", "&")))

        self.assertIn('value="1" selected', formulario)

    def test_categoria_inexistente_da_404(self):
        self.assertEqual(self.cliente.get("/categorias/99").status_code, 404)

    def test_consulta_ve_as_categorias_mas_sem_botoes_de_escrita(self):
        cliente = self._como("lia", "CONSULTA")

        lista = self._html(cliente.get("/categorias"))
        detalhe = self._html(cliente.get("/categorias/1"))

        self.assertIn("Informática", lista)
        self.assertNotIn("Nova categoria", lista)
        self.assertIn("Teclado USB", detalhe)
        self.assertNotIn("Editar categoria", detalhe)
        self.assertNotIn("Cadastrar produto aqui", detalhe)

    def test_pagina_exige_login(self):
        resposta = self.app.test_client().get("/categorias")

        self.assertEqual(resposta.status_code, 302)
        self.assertTrue(resposta.headers["Location"].endswith("/entrar"))


class TestPaginaDoProduto(BasePaginas):
    def test_mostra_nivel_dados_e_historico(self):
        pagina = self._html(self.cliente.get("/produtos/1"))

        self.assertIn("Teclado USB", pagina)
        self.assertIn("TEC-01", pagina)
        self.assertIn('class="medidor baixo"', pagina)
        self.assertIn("R$ 99,90", pagina)
        self.assertIn("+3", pagina)                    # a entrada registrada
        self.assertIn('href="/categorias/1"', pagina)  # volta para a categoria

    def test_botoes_levam_ao_formulario_ja_com_o_produto(self):
        pagina = self._html(self.cliente.get("/produtos/1"))

        for texto in ("Registrar entrada", "Registrar saída", "Ajustar contagem",
                      "Editar produto", "Desativar produto"):
            self.assertIn(texto, pagina)
        self.assertEqual(pagina.count("?produto_id=1"), 3)   # entrada, saída e ajuste
        self.assertEqual(pagina.count("?id=1"), 2)           # editar e desativar

    def test_produto_desativado_oferece_reativar_e_nao_oferece_movimentar(self):
        self._post(_url_da_opcao("Desativar produto"), id="1")

        pagina = self._html(self.cliente.get("/produtos/1"))

        self.assertIn("Reativar produto", pagina)
        self.assertNotIn("?produto_id=1", pagina)

    def test_consulta_so_olha(self):
        cliente = self._como("lia", "CONSULTA")

        pagina = self._html(cliente.get("/produtos/1"))

        self.assertIn("Teclado USB", pagina)
        self.assertNotIn("?produto_id=1", pagina)
        self.assertNotIn("?id=1", pagina)

    def test_produto_inexistente_da_404(self):
        self.assertEqual(self.cliente.get("/produtos/99").status_code, 404)


class TestLinksNasTabelas(BasePaginas):
    def test_listagem_de_produtos_tem_link_no_nome_e_na_categoria_e_botao_editar(self):
        pagina = self._html(self.cliente.get(_url_da_opcao("Listar produtos")))

        self.assertIn('href="/produtos/1"', pagina)
        self.assertIn('href="/categorias/1"', pagina)
        self.assertIn(">Editar</a>", pagina)

    def test_consulta_nao_ganha_botao_editar(self):
        cliente = self._como("lia", "CONSULTA")

        pagina = self._html(cliente.get(_url_da_opcao("Listar produtos")))

        self.assertIn('href="/produtos/1"', pagina)
        self.assertNotIn(">Editar</a>", pagina)

    def test_relatorio_de_estoque_liga_o_produto_mesmo_sem_id_na_tabela(self):
        pagina = self._html(self.cliente.get(_url_da_opcao("Estoque atual")))

        self.assertIn('href="/produtos/1"', pagina)

    def test_historico_de_movimentacoes_liga_o_produto(self):
        pagina = self._html(self.cliente.get(_url_da_opcao("Histórico de movimentações")))

        self.assertIn('href="/produtos/1"', pagina)

    def test_tabela_longa_ganha_caixa_de_filtro(self):
        for i in range(2, 8):
            self._post(
                _url_da_opcao("Cadastrar produto"), codigo=f"CAB-0{i}", nome=f"Cabo {i}",
                preco="10,00", estoque_minimo="1", categoria_id="1",
            )

        pagina = self._html(self.cliente.get(_url_da_opcao("Listar produtos")))

        self.assertIn('data-filtrar="#tabela-resultado"', pagina)

    def test_resumo_por_categoria_vira_relatorio_com_link_para_a_categoria(self):
        pagina = self._html(self.cliente.get(_url_da_opcao("Resumo por categoria")))

        self.assertIn("Informática", pagina)
        self.assertIn('href="/categorias/1"', pagina)


class TestPainel(BasePaginas):
    def test_painel_mostra_ultimas_movimentacoes_e_valor_por_categoria(self):
        painel = self._html(self.cliente.get("/"))

        self.assertIn("Últimas movimentações", painel)
        self.assertIn("Teclado USB", painel)
        self.assertIn("Valor por categoria", painel)
        self.assertIn('href="/categorias/1"', painel)

    def test_painel_sem_movimentacoes_orienta_o_primeiro_passo(self):
        self._criar_funcionario("bia", "ADMIN")
        cliente = self.app.test_client()
        self._post("/entrar", cliente=cliente, login="bia", senha=SENHA)
        conexao = self._banco()
        conexao.execute("DELETE FROM movimentacoes")
        conexao.commit()

        painel = self._html(cliente.get("/"))

        self.assertIn("Nenhuma movimentação registrada ainda.", painel)
