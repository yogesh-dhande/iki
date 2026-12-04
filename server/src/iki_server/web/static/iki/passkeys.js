"use strict";

(() => {
  const form = document.querySelector("#passkey-form");
  const button = form.querySelector("button[type=submit]");
  const error = form.querySelector("[data-passkey-error]");
  const status = form.querySelector("[data-passkey-status]");
  const code = form.elements.namedItem("code");
  let pendingAssertion;

  function decode(text) {
    const base64 = text.replace(/-/g, "+").replace(/_/g, "/");
    return Uint8Array.from(window.atob(base64), (letter) => letter.charCodeAt(0));
  }

  function encode(buffer) {
    if (buffer == null) return null;
    const bytes = new Uint8Array(buffer);
    let text = "";
    for (const byte of bytes) text += String.fromCharCode(byte);
    return window.btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function options(publicKey) {
    publicKey.challenge = decode(publicKey.challenge);
    if (publicKey.user) publicKey.user.id = decode(publicKey.user.id);
    for (const key of ["allowCredentials", "excludeCredentials"]) {
      for (const item of publicKey[key] || []) item.id = decode(item.id);
    }
    return { publicKey };
  }

  function serialize(credential) {
    if (!credential) throw new Error("No passkey was returned. Try again.");
    const response = { clientDataJSON: encode(credential.response.clientDataJSON) };
    for (const field of ["attestationObject", "authenticatorData", "signature", "userHandle"]) {
      if (field in credential.response) response[field] = encode(credential.response[field]);
    }
    return { id: credential.id, rawId: encode(credential.rawId), type: credential.type, response };
  }

  async function post(url, data) {
    const response = await window.fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": form.elements.namedItem("csrfmiddlewaretoken").value,
      },
      body: JSON.stringify(data),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok)
      throw new Error(result.error || "Iki couldn’t finish this request. Try again.");
    return result;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    error.textContent = "";
    if (!window.PublicKeyCredential || !navigator.credentials) {
      error.textContent = "This browser or address doesn’t support passkeys.";
      return;
    }
    button.disabled = true;
    form.setAttribute("aria-busy", "true");
    try {
      if (code && !pendingAssertion) {
        const registration = await post(form.action, { code: code.value });
        const made = await navigator.credentials.create(options(registration.publicKey));
        pendingAssertion = await post(form.dataset.confirm, {
          ceremony: registration.ceremony,
          credential: serialize(made),
        });
        code.value = "";
        code.required = false;
        form.querySelector("[data-code-field]").hidden = true;
        button.textContent = "Sign in with your passkey";
        status.textContent = "Passkey created. Sign in with it to finish setup.";
        return;
      }
      const challenge = pendingAssertion || (await post(form.action, {}));
      const assertion = await navigator.credentials.get(
        options(window.structuredClone(challenge.publicKey)),
      );
      const credential = serialize(assertion);
      // The server consumes a submitted challenge. After a rejection, start a new one.
      pendingAssertion = undefined;
      const result = await post(form.dataset.finish, {
        ceremony: challenge.ceremony,
        credential,
        next: form.elements.namedItem("next").value,
      });
      window.location.assign(result.redirect);
    } catch (failure) {
      if (code && !pendingAssertion) {
        code.required = true;
        form.querySelector("[data-code-field]").hidden = false;
        button.textContent = "Create a passkey";
        status.textContent = "";
      }
      error.textContent =
        failure.name === "NotAllowedError"
          ? "The passkey prompt was cancelled or timed out. Try again."
          : failure.message || "Iki couldn’t verify your passkey.";
    } finally {
      button.disabled = false;
      form.removeAttribute("aria-busy");
      if (pendingAssertion) button.focus();
    }
  });
})();
