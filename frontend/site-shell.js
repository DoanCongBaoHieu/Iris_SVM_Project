(() => {
    const links = Array.from(document.querySelectorAll(".navbar [data-nav-page]"));
    const page = document.body.dataset.page;
    const standaloneRoutes = {
        prediction: "index.html",
        history: "history.html",
        evaluation: "evaluation.html",
        dataset: "dataset.html",
        process: "process.html",
        api: "project.html",
        introduction: "introduction.html"
    };

    links.forEach(link => {
        const navPage = link.dataset.navPage;
        const href = standaloneRoutes[navPage];
        if (!href) {
            console.error(`Unknown navigation page: ${navPage}`);
            return;
        }
        link.href = new URL(href, document.baseURI).href;
    });

    function setActivePage(pageName) {
        links.forEach(link => {
            const active = link.dataset.navPage === pageName;
            link.classList.toggle("is-active", active);
            if (active) link.setAttribute("aria-current", "location");
            else link.removeAttribute("aria-current");
        });
    }

    setActivePage(page);
    function scrollToCurrentHash() {
        const targetId = decodeURIComponent(window.location.hash.slice(1));
        document.getElementById(targetId)?.scrollIntoView();
    }

    window.addEventListener("hashchange", scrollToCurrentHash);
    window.addEventListener("popstate", scrollToCurrentHash);
    if (window.location.hash) window.requestAnimationFrame(scrollToCurrentHash);

    const guest = irisAccess.isGuest();
    document.getElementById("user-account").classList.toggle("is-guest", guest);
    document.getElementById("current-username").textContent = guest ? "Khách" : irisAccess.member.username;
    document.getElementById("user-account").classList.remove("hidden");
    document.getElementById("change-password-button").classList.toggle("hidden", guest || irisAccess.sso);
    document.getElementById("logout-button").classList.toggle("hidden", guest);
    document.getElementById("guest-account").classList.toggle("hidden", !guest);
    document.getElementById("guest-avatar").classList.toggle("hidden", !guest);

    document.addEventListener("click", async event => {
        if (event.target.closest("[data-leave-guest]") && guest) {
            event.preventDefault();
            irisAccess.leave();
            return;
        }
        if (event.target.closest("#change-password-button") && !guest && !irisAccess.sso) {
            document.getElementById("change-password-modal")?.classList.remove("hidden");
        }
        const logout = event.target.closest("#logout-button");
        if (!logout || guest || logout.disabled) return;

        logout.disabled = true;
        const status = document.getElementById("logout-status");
        status.textContent = "";
        try {
            const response = await irisAccess.request(`${irisAccess.baseUrl}${irisAccess.sso ? "/auth/sso/logout" : "/logout"}`, { method: "POST" });
            if (!response.ok && response.status !== 401) throw new Error();
            irisAccess.leave();
        } catch {
            status.textContent = "Không thể đăng xuất. Vui lòng thử lại.";
            logout.disabled = false;
        }
    });
})();
