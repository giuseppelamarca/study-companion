{
  const form = document.getElementById("login");
  const error = document.getElementById("error");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.hidden = true;
    const response = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Companion": "1" },
      body: JSON.stringify({ token: document.getElementById("token").value }),
    }).catch(() => null);
    if (response && response.ok) {
      location.href = "/";
      return;
    }
    const data = response ? await response.json().catch(() => ({})) : {};
    error.textContent = data.detail || "Cannot reach the mini PC.";
    error.hidden = false;
  });
}
