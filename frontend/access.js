(() => {
    const local = ["localhost", "127.0.0.1"].includes(location.hostname);
    const baseUrl = location.pathname.startsWith("/app/")
        ? location.origin
        : local ? (location.port === "5501" ? "http://localhost:8001" : "http://localhost:8000")
        : "https://iris-svm-api-oar1.onrender.com";
    const tokenKey = "iris_access_token";
    let member = null;
    let sso = false;
    let modePromise;

    function clear() {
        member = null;
        sessionStorage.removeItem("access_mode");
        sessionStorage.removeItem(tokenKey);
        for (const key of ["user_id", "username", "auth_provider"]) localStorage.removeItem(key);
        for (let index = sessionStorage.length - 1; index >= 0; index -= 1) {
            const key = sessionStorage.key(index);
            if (key?.startsWith("iris-classifier:batch:v1:user:")) sessionStorage.removeItem(key);
        }
    }

    function isGuest() {
        return sessionStorage.getItem("access_mode") === "guest";
    }

    function leave(destination = "login-form.html") {
        clear();
        location.replace(destination);
    }

    function loadMode() {
        modePromise ??= fetch(baseUrl + "/auth/config", { cache: "no-store", credentials: "omit" })
            .then(async response => {
                if (!response.ok) throw new Error("Không thể tải cấu hình đăng nhập.");
                sso = (await response.json()).sso_enabled === true;
                if (sso) sessionStorage.removeItem(tokenKey);
                return sso;
            });
        return modePromise;
    }

    async function request(url, options = {}, redirectOnUnauthorized = true) {
        const headers = new Headers(options.headers);
        const guest = isGuest();
        const token = !guest && !sso ? sessionStorage.getItem(tokenKey) : null;
        const useCookie = !guest && sso;
        headers.delete("Authorization");
        if (token) headers.set("Authorization", "Bearer " + token);
        const response = await fetch(url, {
            ...options, headers, credentials: useCookie ? "include" : "omit", cache: "no-store"
        });
        if (response.status === 401 && (token || useCookie) && redirectOnUnauthorized) leave();
        return response;
    }

    async function initialize() {
        if (isGuest()) return true;
        await loadMode();
        if (!sso && !sessionStorage.getItem(tokenKey)) return false;
        const response = await request(baseUrl + (sso ? "/auth/sso/me" : "/session"), {}, false);
        if (response.status === 401) {
            clear();
            return false;
        }
        if (!response.ok) throw new Error("Không thể xác minh phiên đăng nhập.");
        member = await response.json();
        return true;
    }

    function beginSSO(register = false) {
        clear();
        location.assign(baseUrl + "/auth/sso/login" + (register ? "?register=true" : ""));
    }

    window.irisAccess = {
        baseUrl,
        clear,
        initialize,
        loadMode,
        beginSSO,
        get sso() { return sso; },
        isGuest,
        leave,
        request,
        get member() { return member; },
        startGuest() {
            clear();
            sessionStorage.setItem("access_mode", "guest");
        },
        startMember(token) {
            clear();
            sessionStorage.setItem(tokenKey, token);
        }
    };
})();
