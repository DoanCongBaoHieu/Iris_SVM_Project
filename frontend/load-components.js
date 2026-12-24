const COMPONENT_PATHS = {
    "account-modal": "components/account-modal.html?v=1",
    "api-footer": "components/api-footer.html?v=16",
    "batch-prediction": "components/batch-prediction.html?v=10",
    "contact-footer": "components/contact-footer.html?v=3",
    dataset: "components/dataset.html?v=11",
    evaluation: "components/evaluation.html?v=15",
    header: "components/header.html?v=19",
    history: "components/history.html?v=11",
    "model-info": "components/model-info.html?v=13",
    prediction: "components/prediction.html?v=18",
    process: "components/process.html?v=8",
    "svm-theory": "components/svm-theory.html?v=10"
};

async function loadComponent(name) {
    const container = document.getElementById(`comp-${name}`);

    if (!container) {
        throw new Error(`Missing component container: #comp-${name}`);
    }

    const response = await fetch(new URL(COMPONENT_PATHS[name], document.baseURI));
    if (!response.ok) {
        throw new Error(`Unable to load component: ${COMPONENT_PATHS[name]}`);
    }

    container.innerHTML = await response.text();
}

function loadScript(src) {
    return new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = new URL(src, document.baseURI).href;
        script.onload = resolve;
        script.onerror = () => reject(new Error(`Unable to load script: ${src}`));
        document.body.appendChild(script);
    });
}

document.addEventListener("DOMContentLoaded", async () => {
    const page = document.body;
    const componentNames = (page.dataset.components || "")
        .split(",")
        .map(name => name.trim())
        .filter(Boolean);
    const components = ["header", ...componentNames];

    try {
        const access = await irisAccess.initialize();
        if (access === false) location.replace("login.html");
        if (!access) return;
        if (!irisAccess.isGuest() && !irisAccess.sso) components.push("account-modal");

        const uniqueComponents = [...new Set(components)];
        const unknownComponents = uniqueComponents.filter(name => !COMPONENT_PATHS[name]);
        if (unknownComponents.length) {
            throw new Error(`Unknown components: ${unknownComponents.join(", ")}`);
        }

        await Promise.all(uniqueComponents.map(loadComponent));
        if (irisAccess.isGuest()) {
            const history = document.getElementById("comp-history");
            const emptyState = document.getElementById("guest-history-template");
            if (history && emptyState) history.replaceChildren(emptyState.content.cloneNode(true));
            document.getElementById("guest-prediction-note")?.classList.remove("hidden");
        }
        await loadScript("site-shell.js?v=17");

        for (const src of (page.dataset.scripts || "").split(",").map(item => item.trim()).filter(Boolean)) {
            await loadScript(src);
        }
    } catch (error) {
        console.error("Unable to initialize the page:", error);
        const status = document.createElement("p");
        status.setAttribute("role", "alert");
        status.textContent = "Không thể tải trang. Vui lòng thử tải lại.";
        page.prepend(status);
    }
});

// Never restore stale account UI or guest results from a browser back/forward snapshot.
window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
});
