/**
 * Utilitários criptográficos SHA-256 (Web Crypto API).
 * Usado para verificação de credenciais e integridade da trilha de supervisão.
 */
(function (global) {
  "use strict";

  const GENESE = "0".repeat(64);

  async function sha256(texto) {
    const dados = new TextEncoder().encode(texto);
    const digest = await crypto.subtle.digest("SHA-256", dados);
    return Array.from(new Uint8Array(digest))
      .map(function (byte) {
        return byte.toString(16).padStart(2, "0");
      })
      .join("");
  }

  function truncar(hash, casas) {
    casas = casas || 16;
    return hash.slice(0, casas) + "…";
  }

  async function hashCredencial(usuario, senha) {
    return {
      usuario: await sha256(usuario.trim().toLowerCase()),
      senha: await sha256(senha),
    };
  }

  async function hashRegistro(payload) {
    return sha256(JSON.stringify(payload));
  }

  global.GeoCrypto = {
    GENESE: GENESE,
    sha256: sha256,
    truncar: truncar,
    hashCredencial: hashCredencial,
    hashRegistro: hashRegistro,
  };
})(window);
