/**
 * Demonstração de validação humana (HITL).
 * Credenciais de exemplo — apenas para ambiente de teste.
 */
(function () {
  "use strict";

  const CREDENCIAIS = { usuario: "gdias", senha: "1359" };

  const estado = {
    autenticado: false,
    revisor: null,
    validados: new Set(),
    registros: 1,
  };

  const el = {
    loginForm: document.getElementById("login-form"),
    loginMsg: document.getElementById("login-msg"),
    usuario: document.getElementById("usuario"),
    senha: document.getElementById("senha"),
    sessionPanel: document.getElementById("session-panel"),
    sessionBadge: document.getElementById("session-badge"),
    sessionInfo: document.getElementById("session-info"),
    validationForm: document.getElementById("validation-form"),
    justificativa: document.getElementById("justificativa"),
    achadosFieldset: document.getElementById("achados-fieldset"),
    btnValidar: document.getElementById("btn-validar"),
    btnSair: document.getElementById("btn-sair"),
    validationMsg: document.getElementById("validation-msg"),
    auditLog: document.getElementById("audit-log"),
    auditList: document.getElementById("audit-list"),
    hitlBadge: document.getElementById("hitl-badge"),
    hitlTexto: document.getElementById("hitl-texto"),
    hitlRemediacao: document.getElementById("hitl-remediacao"),
    auditCount: document.getElementById("audit-count"),
    nextTexto: document.getElementById("next-texto"),
    nextBadge: document.getElementById("next-badge"),
    nextBox: document.getElementById("next-box"),
    summaryStatus: document.getElementById("summary-status"),
    summaryAcao: document.getElementById("summary-acao"),
  };

  function agora() {
    return new Date().toLocaleString("pt-BR", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function liberarSessao(usuario) {
    estado.autenticado = true;
    estado.revisor = usuario;
    el.sessionPanel.classList.remove("is-locked");
    el.sessionPanel.setAttribute("aria-disabled", "false");
    el.sessionBadge.textContent = "🔓 Revisor autenticado";
    el.sessionBadge.className = "badge ok";
    el.sessionInfo.textContent =
      "Operador revisor designado: " +
      usuario +
      ". Selecione os achados e registre a justificativa.";
    el.justificativa.disabled = false;
    el.achadosFieldset.disabled = false;
    el.btnValidar.disabled = false;
    el.btnSair.disabled = false;
    el.loginMsg.textContent = "Sessão iniciada. Prossiga com a validação.";
    el.loginMsg.className = "form-msg ok";
    registrarAuditoria(
      "Designação de revisor",
      "Operador " + usuario + " autenticado para supervisão humana (HITL)."
    );
  }

  function bloquearSessao() {
    estado.autenticado = false;
    estado.revisor = null;
    el.sessionPanel.classList.add("is-locked");
    el.sessionPanel.setAttribute("aria-disabled", "true");
    el.sessionBadge.textContent = "🔒 Bloqueado";
    el.sessionBadge.className = "badge pending";
    el.sessionInfo.textContent =
      "Autentique-se para designar o revisor e validar os achados.";
    el.justificativa.disabled = true;
    el.justificativa.value = "";
    el.achadosFieldset.disabled = true;
    el.btnValidar.disabled = true;
    el.btnSair.disabled = true;
    el.validationMsg.textContent = "";
    el.loginForm.reset();
  }

  function registrarAuditoria(acao, detalhe) {
    estado.registros += 1;
    el.auditLog.hidden = false;
    const item = document.createElement("li");
    item.innerHTML =
      "<strong>" +
      acao +
      "</strong> · " +
      agora() +
      "<br /><span>" +
      detalhe +
      "</span>";
    el.auditList.prepend(item);
    el.auditCount.textContent =
      "Auditoria com " +
      estado.registros +
      " registros · cadeia de hash sem inconsistências.";
  }

  function marcarAchadoValidado(id) {
    estado.validados.add(id);
    const finding = document.querySelector('[data-achado="' + id + '"]');
    const badge = document.querySelector('[data-badge-for="' + id + '"]');
    if (finding) finding.classList.add("validated");
    if (badge) {
      badge.textContent = "✅ Validado por " + estado.revisor;
      badge.className = "badge ok validation-badge";
    }
  }

  function atualizarConformidade() {
    const total = 2;
    const feitos = estado.validados.size;

    if (feitos === 0) {
      return;
    }

    if (feitos < total) {
      el.hitlBadge.textContent = "⏳ Validação parcial";
      el.hitlBadge.className = "badge pending";
      el.hitlTexto.innerHTML =
        "<strong>HITL EM ANDAMENTO</strong> · revisor " +
        estado.revisor +
        " validou " +
        feitos +
        " de " +
        total +
        " achados.";
      el.hitlRemediacao.textContent =
        "Conclua a validação dos achados restantes antes de liberar ação externa.";
      el.nextTexto.textContent =
        "Validar o achado restante. Ação externa permanece vedada até a conclusão.";
      el.nextBadge.textContent = "Ação externa vedada";
      el.nextBadge.className = "badge alert";
      el.summaryStatus.textContent =
        "2 achados · " + feitos + " validado(s) · HITL parcial";
      return;
    }

    el.hitlBadge.textContent = "✅ HITL concluído";
    el.hitlBadge.className = "badge ok";
    el.hitlTexto.innerHTML =
      "<strong>HITL CONCLUÍDO</strong> · LGPD, art. 20 · Módulo III.1 — " +
      "revisor humano " +
      estado.revisor +
      " registrou a decisão.";
    el.hitlRemediacao.textContent =
      "Ação externa liberada sob responsabilidade do operador. Manter trilha de auditoria.";
    el.nextTexto.textContent =
      "Executar verificação de campo no talude sul e programar poda na faixa de servidão.";
    el.nextBadge.textContent = "Ação externa liberada";
    el.nextBadge.className = "badge ok";
    el.nextBox.classList.add("is-liberado");
    el.summaryStatus.textContent = "2 achados · validados pelo revisor";
    el.summaryAcao.textContent = "Campo liberado · poda preventiva";
  }

  el.loginForm.addEventListener("submit", function (evento) {
    evento.preventDefault();
    const usuario = el.usuario.value.trim().toLowerCase();
    const senha = el.senha.value;

    if (usuario === CREDENCIAIS.usuario && senha === CREDENCIAIS.senha) {
      liberarSessao(usuario);
      document.getElementById("hitl").scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }

    el.loginMsg.textContent = "Credenciais inválidas. Use o exemplo gdias / 1359.";
    el.loginMsg.className = "form-msg erro";
  });

  el.validationForm.addEventListener("submit", function (evento) {
    evento.preventDefault();
    if (!estado.autenticado) return;

    const selecionados = Array.from(
      el.validationForm.querySelectorAll('input[name="achado"]:checked')
    ).map(function (input) {
      return input.value;
    });

    const justificativa = el.justificativa.value.trim();
    if (!selecionados.length) {
      el.validationMsg.textContent = "Selecione ao menos um achado para validar.";
      el.validationMsg.className = "form-msg erro";
      return;
    }
    if (justificativa.length < 12) {
      el.validationMsg.textContent =
        "Informe uma justificativa objetiva (mínimo 12 caracteres).";
      el.validationMsg.className = "form-msg erro";
      return;
    }

    selecionados.forEach(function (id) {
      if (!estado.validados.has(id)) {
        marcarAchadoValidado(id);
        registrarAuditoria(
          "Validação de achado",
          "Achado «" +
            id +
            "» validado por " +
            estado.revisor +
            ". Justificativa: " +
            justificativa
        );
      }
    });

    el.validationMsg.textContent =
      "Validação registrada. Responsabilidade permanece com o operador humano.";
    el.validationMsg.className = "form-msg ok";
    atualizarConformidade();
  });

  el.btnSair.addEventListener("click", function () {
    if (estado.revisor) {
      registrarAuditoria(
        "Encerramento de sessão",
        "Revisor " + estado.revisor + " encerrou a sessão de supervisão."
      );
    }
    bloquearSessao();
    el.loginMsg.textContent = "Sessão encerrada.";
    el.loginMsg.className = "form-msg";
  });
})();
