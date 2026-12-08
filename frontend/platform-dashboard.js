const platformDashboard = document.querySelector("#platform-owner-dashboard");

function platformNode(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderPlatformModules(modules) {
  const grid = document.querySelector("#platform-module-grid");
  grid.replaceChildren();
  for (const module of modules) {
    const card = platformNode("article", "platform-module-card");
    card.append(
      platformNode("span", "platform-module-category", module.category),
      platformNode("strong", "", module.name),
      platformNode(
        "span",
        "platform-module-status status-" + module.status.replaceAll("_", "-"),
        module.status.replaceAll("_", " "),
      ),
    );
    grid.append(card);
  }
}

function renderPlatformDeployments(target, result) {
  const container = document.querySelector(
    target === "preview" ? "#platform-preview-deployments" : "#platform-production-deployments",
  );
  container.replaceChildren();
  if (result.status !== "connected") {
    const reason = result.status === "not_configured"
      ? "Vercel connection is not configured on the application server."
      : "Vercel deployment information is temporarily unavailable.";
    container.append(platformNode("p", "panel-copy", reason));
    return;
  }
  if (!result.items.length) {
    container.append(platformNode("p", "panel-copy", "No matching deployments found."));
    return;
  }
  for (const item of result.items) {
    const card = platformNode("article", "platform-deployment-card");
    const heading = platformNode("div", "platform-deployment-heading");
    heading.append(
      platformNode("strong", "", item.branch || "Deployment"),
      platformNode("span", "deployment-state", item.state),
    );
    const meta = platformNode(
      "p",
      "panel-copy",
      [item.message, item.created_at ? new Date(item.created_at).toLocaleString() : ""]
        .filter(Boolean).join(" · "),
    );
    const link = platformNode("a", "deployment-link", "Open deployment");
    link.href = item.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    card.append(heading, meta, link);
    container.append(card);
  }
}


function renderPlatformDevelopment(target, result) {
  const container = document.querySelector(
    target === "pulls" ? "#platform-pull-requests" : "#platform-open-issues",
  );
  container.replaceChildren();
  if (result.status !== "connected") {
    container.append(platformNode("p", "panel-copy", "Development tracker is unavailable."));
    return;
  }
  if (!result.items.length) {
    container.append(platformNode("p", "panel-copy", "No open items."));
    return;
  }
  for (const item of result.items) {
    const row = platformNode("article", "platform-deployment-card");
    const title = platformNode("strong", "", "#" + item.number + " · " + item.title);
    const meta = platformNode(
      "p",
      "panel-copy",
      [item.branch, item.updated_at ? new Date(item.updated_at).toLocaleString() : ""]
        .filter(Boolean).join(" · "),
    );
    const link = platformNode("a", "deployment-link", "Open on GitHub");
    try {
      const url = new URL(item.url);
      if (url.protocol !== "https:" || url.hostname !== "github.com") continue;
      link.href = url.href;
    } catch {
      continue;
    }
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    row.append(title, meta, link);
    container.append(row);
  }
}

async function loadPlatformOwnerDashboard() {
  if (!platformDashboard || platformDashboard.hidden) return;
  const message = document.querySelector("#platform-dashboard-message");
  message.textContent = "Refreshing platform information…";
  try {
    const response = await fetch("/api/auth/platform/overview", {
      credentials: "same-origin",
      headers: {Accept: "application/json"},
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Platform overview could not be loaded.");
    renderPlatformModules(data.modules || []);
    const health = data.system_health || {status: "unknown", database: "unknown"};
    document.querySelector("#platform-system-health").textContent =
      "Application: " + health.status + " · Database: " + health.database;
    renderPlatformDevelopment("pulls", data.development.pull_requests);
    renderPlatformDevelopment("issues", data.development.issues);
    renderPlatformDeployments("preview", data.deployments.preview);
    renderPlatformDeployments("production", data.deployments.production);
    document.querySelector("#platform-security-boundary").textContent =
      data.security_boundary || "Company business data remains tenant-isolated.";
    message.textContent = "Platform information refreshed.";
  } catch (error) {
    message.textContent = error.message;
  }
}

window.loadPlatformOwnerDashboard = loadPlatformOwnerDashboard;
document.querySelector("#platform-dashboard-refresh")?.addEventListener(
  "click", loadPlatformOwnerDashboard,
);
