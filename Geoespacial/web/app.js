/**
 * Validação humana (HITL) com credenciais e registros protegidos por SHA-256.
 * Conteúdo sensível do supervisor fica no cofre em memória; a trilha pública
 * exibe apenas hashes. O cofre só abre com reautenticação explícita.
 */
(function () {
  "use strict";

  /** Hashes SHA-256 pré-calculados — gdias / 1359 (demonstração). */
  const CREDENCIAIS_HASH = {
    usuario: "c8da2f36a20074ec8abe54b72797a87d9701957160ed2f1ac741efde5519494b",
    senha: "80b6b4d2701219ca5adae9c5de9f7a00cb5773ee51ac5c446cb4b8c31704904e",
  };

  const estado = {
    autenticado: false,
    revisor: null,
    revisorHash: null,
    validados: new Set(),
    registros: 1,
    hashAnterior: GeoCrypto.GENESE,
    cofreAberto: false,
    /** Registros sensíveis — somente em memória, acessíveis no cofre. */
    cofre: [],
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
    cofreSection: document.getElementById("cofre-section"),
    cofreLocked: document.getElementById("cofre-locked"),
    cofreUnlockForm: document.getElementById("cofre-unlock-form"),
    cofreSenha: document.getElementById("cofre-senha"),
    cofreUnlockMsg: document.getElementById("cofre-unlock-msg"),
    cofreContent: document.getElementById("cofre-content"),
    cofreList: document.getElementById("cofre-list"),
    btnOcultarCofre: document.getElementById("btn-ocultar-cofre"),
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

  function agoraIso() {
    return new Date().toISOString();
  }

  async function credenciaisValidas(usuario, senha) {
    const hashes = await GeoCrypto.hashCredencial(usuario, senha);
    return (
      hashes.usuario === CREDENCIAIS_HASH.usuario &&
      hashes.senha === CREDENCIAIS_HASH.senha
    );
  }

  function liberarSessao(usuario, revisorHash) {
    estado.autenticado = true;
    estado.revisor = usuario;
    estado.revisorHash = revisorHash;
    el.sessionPanel.classList.remove("is-locked");
    el.sessionPanel.setAttribute("aria-disabled", "false");
    el.sessionBadge.textContent = "🔓 Revisor autenticado";
    el.sessionBadge.className = "badge ok";
    el.sessionInfo.textContent =
      "Revisor designado (identidade protegida por SHA-256). " +
      "Registre a validação; detalhes sensíveis ficam no cofre.";
    el.justificativa.disabled = false;
    el.achadosFieldset.disabled = false;
    el.btnValidar.disabled = false;
    el.btnSair.disabled = false;
    el.loginMsg.textContent = "Sessão iniciada. Prossiga com a validação.";
    el.loginMsg.className = "form-msg ok";
    el.cofreSection.hidden = false;
  }

  function bloquearSessao() {
    estado.autenticado = false;
    estado.revisor = null;
    estado.revisorHash = null;
    fecharCofre();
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

  function fecharCofre() {
    estado.cofreAberto = false;
    el.cofreLocked.hidden = false;
    el.cofreContent.hidden = true;
    el.cofreSenha.value = "";
    el.cofreUnlockMsg.textContent = "";
    el.cofreList.innerHTML = "";
  }

  function abrirCofre() {
    estado.cofreAberto = true;
    el.cofreLocked.hidden = true;
    el.cofreContent.hidden = false;
    renderizarCofre();
  }

  async function registrarAuditoria(acao, conteudoSensivel) {
    estado.registros += 1;
    const momento = agoraIso();
    const conteudoHash = await GeoCrypto.sha256(conteudoSensivel);
    const payload = {
      indice: estado.registros - 1,
      momento: momento,
      acao: acao,
      conteudoHash: conteudoHash,
      revisorHash: estado.revisorHash || null,
      hashAnterior: estado.hashAnterior,
    };
    const hashRegistro = await GeoCrypto.hashRegistro(payload);
    payload.hashRegistro = hashRegistro;
    estado.hashAnterior = hashRegistro;

    estado.cofre.unshift({
      acao: acao,
      momento: agora(),
      momentoIso: momento,
      conteudo: conteudoSensivel,
      conteudoHash: conteudoHash,
      revisor: estado.revisor,
      revisorHash: estado.revisorHash,
      hashRegistro: hashRegistro,
    });

    el.auditLog.hidden = false;
    const item = document.createElement("li");
    item.className = "audit-item-hash";
    item.innerHTML =
      "<strong>" +
      acao +
      "</strong> · " +
      agora() +
      '<br /><code class="hash-line">SHA-256: ' +
      GeoCrypto.truncar(conteudoHash, 20) +
      "</code>" +
      '<br /><code class="hash-line">Encadeamento: ' +
      GeoCrypto.truncar(hashRegistro, 20) +
      "</code>" +
      '<p class="hash-note">Conteúdo sensível protegido. Desbloqueie o cofre para visualizar.</p>';
    el.auditList.prepend(item);

    el.auditCount.textContent =
      "Auditoria com " +
      estado.registros +
      " registros · cadeia SHA-256 íntegra (hashes públicos).";
  }

  function renderizarCofre() {
    el.cofreList.innerHTML = "";
    if (!estado.cofre.length) {
      el.cofreList.innerHTML =
        '<p class="cofre-empty">Nenhum registro sensível ainda.</p>';
      return;
    }

    estado.cofre.forEach(function (registro) {
      const card = document.createElement("article");
      card.className = "cofre-card";
      card.innerHTML =
        "<header><strong>" +
        registro.acao +
        "</strong><span>" +
        registro.momento +
        "</span></header>" +
        "<p class=\"cofre-body\">" +
        escapeHtml(registro.conteudo) +
        "</p>" +
        "<dl class=\"cofre-meta\">" +
        "<div><dt>Revisor</dt><dd>" +
        escapeHtml(registro.revisor || "—") +
        "</dd></div>" +
        "<div><dt>Hash revisor</dt><dd><code>" +
        GeoCrypto.truncar(registro.revisorHash || "", 24) +
        "</code></dd></div>" +
        "<div><dt>Hash conteúdo</dt><dd><code>" +
        GeoCrypto.truncar(registro.conteudoHash, 24) +
        "</code></dd></div>" +
        "<div><dt>Hash registro</dt><dd><code>" +
        GeoCrypto.truncar(registro.hashRegistro, 24) +
        "</code></dd></div>" +
        "</dl>";
      el.cofreList.appendChild(card);
    });
  }

  function escapeHtml(texto) {
    return texto
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function marcarAchadoValidado(id) {
    estado.validados.add(id);
    const finding = document.querySelector('[data-achado="' + id + '"]');
    const badge = document.querySelector('[data-badge-for="' + id + '"]');
    if (finding) finding.classList.add("validated");
    if (badge) {
      badge.textContent = "✅ Validado (revisor autenticado)";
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
        "<strong>HITL EM ANDAMENTO</strong> · " +
        feitos +
        " de " +
        total +
        " achados validados (identidade do revisor protegida).";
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
      "revisor humano registrou a decisão (dados sensíveis no cofre SHA-256).";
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

  el.loginForm.addEventListener("submit", async function (evento) {
    evento.preventDefault();
    const usuario = el.usuario.value.trim().toLowerCase();
    const senha = el.senha.value;

    if (await credenciaisValidas(usuario, senha)) {
      const revisorHash = await GeoCrypto.sha256(usuario);
      liberarSessao(usuario, revisorHash);
      await registrarAuditoria(
        "Designação de revisor",
        "Operador autenticado para supervisão humana (HITL). " +
          "Hash revisor: " +
          GeoCrypto.truncar(revisorHash, 16)
      );
      document.getElementById("hitl").scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }

    el.loginMsg.textContent = "Credenciais inválidas. Use o exemplo gdias / 1359.";
    el.loginMsg.className = "form-msg erro";
  });

  el.validationForm.addEventListener("submit", async function (evento) {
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

    for (const id of selecionados) {
      if (!estado.validados.has(id)) {
        marcarAchadoValidado(id);
        await registrarAuditoria(
          "Validação de achado",
          "Achado «" +
            id +
            "» validado. Justificativa: " +
            justificativa +
            " · Revisor hash: " +
            GeoCrypto.truncar(estado.revisorHash, 16)
        );
      }
    }

    el.validationMsg.textContent =
      "Validação registrada (SHA-256). Detalhes no cofre de supervisão.";
    el.validationMsg.className = "form-msg ok";
    if (estado.cofreAberto) {
      renderizarCofre();
    }
    atualizarConformidade();
  });

  el.btnSair.addEventListener("click", async function () {
    if (estado.revisor) {
      await registrarAuditoria(
        "Encerramento de sessão",
        "Revisor encerrou a sessão de supervisão."
      );
    }
    bloquearSessao();
    el.loginMsg.textContent = "Sessão encerrada. Cofre oculto.";
    el.loginMsg.className = "form-msg";
  });

  el.cofreUnlockForm.addEventListener("submit", async function (evento) {
    evento.preventDefault();
    if (!estado.autenticado) {
      el.cofreUnlockMsg.textContent = "Autentique-se primeiro como revisor.";
      el.cofreUnlockMsg.className = "form-msg erro";
      return;
    }

    const senha = el.cofreSenha.value;
    const senhaHash = await GeoCrypto.sha256(senha);
    if (senhaHash !== CREDENCIAIS_HASH.senha) {
      el.cofreUnlockMsg.textContent = "Senha incorreta. Cofre permanece bloqueado.";
      el.cofreUnlockMsg.className = "form-msg erro";
      return;
    }

    el.cofreUnlockMsg.textContent = "Cofre desbloqueado. Oculte ao terminar.";
    el.cofreUnlockMsg.className = "form-msg ok";
    abrirCofre();
  });

  el.btnOcultarCofre.addEventListener("click", function () {
    fecharCofre();
    el.cofreUnlockMsg.textContent = "Cofre oculto. Reautentique para visualizar novamente.";
    el.cofreUnlockMsg.className = "form-msg";
  });
})();
