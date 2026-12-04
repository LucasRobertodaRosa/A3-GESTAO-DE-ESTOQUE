// A política de segurança do site não permite scripts inline; tudo fica aqui.

// 1) Confirmação antes de enviar formulários marcados com data-confirmar.
document.addEventListener("submit", function (evento) {
  var mensagem = evento.target.getAttribute("data-confirmar");
  if (mensagem && !window.confirm(mensagem)) {
    evento.preventDefault();
  }
});

// 2) Menu: sempre aberto em telas largas; recolhido (botão "Menu") em telas estreitas.
(function () {
  var menu = document.querySelector("details.menu-toggle");
  if (!menu || !window.matchMedia) { return; }
  var larga = window.matchMedia("(min-width: 861px)");
  function ajustar() { menu.open = larga.matches; }
  ajustar();
  if (larga.addEventListener) { larga.addEventListener("change", ajustar); }
})();

// 3) Filtro de tabela: <input data-filtrar="#tabela"> esconde as linhas que não contêm o texto
//    (sem diferenciar maiúsculas nem acentos) e atualiza o contador [data-contagem="#tabela"].
(function () {
  function normalizar(texto) {
    return texto.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  }
  document.querySelectorAll("input[data-filtrar]").forEach(function (campo) {
    var tabela = document.querySelector(campo.getAttribute("data-filtrar"));
    var contador = document.querySelector('[data-contagem="' + campo.getAttribute("data-filtrar") + '"]');
    if (!tabela) { return; }
    var linhas = Array.prototype.slice.call(tabela.tBodies[0].rows);
    var textos = linhas.map(function (linha) { return normalizar(linha.textContent); });

    function filtrar() {
      var termo = normalizar(campo.value.trim());
      var visiveis = 0;
      linhas.forEach(function (linha, i) {
        var mostrar = termo === "" || textos[i].indexOf(termo) !== -1;
        linha.hidden = !mostrar;
        if (mostrar) { visiveis += 1; }
      });
      if (contador) {
        contador.textContent = termo === ""
          ? linhas.length + (linhas.length === 1 ? " registro" : " registros")
          : visiveis + " de " + linhas.length + (linhas.length === 1 ? " registro" : " registros");
      }
    }
    campo.addEventListener("input", filtrar);
  });
})();
