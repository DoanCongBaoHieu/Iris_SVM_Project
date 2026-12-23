(() => {
    const baseUrl = ["localhost", "127.0.0.1"].includes(location.hostname)
        ? "http://localhost:8000"
        : "https://iris-svm-api-oar1.onrender.com";
    const tokenKey = "iris_access_token";
    let member = null;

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

    async function request(url, options = {}, redirectOnUnauthorized = true) {
        const headers = new Headers(options.headers);
        const token = isGuest() ? null : sessionStorage.getItem(tokenKey);
        headers.delete("Authorization");
        if (token) headers.set("Authorization", `Bearer ${token}`);
        const response = await fetch(url, { ...options, headers, credentials: "omit", cache: "no-store" });
        if (response.status === 401 && token && redirectOnUnauthorized) leave();
        return response;
    }

    async function initialize() {
        if (isGuest()) return true;
        if (!sessionStorage.getItem(tokenKey)) return false;
        const response = await request(`${baseUrl}/session`, {}, false);
        if (response.status === 401) {
            leave();
            return null;
        }
        if (!response.ok) throw new Error("Không thể xác minh phiên đăng nhập.");
        member = await response.json();
        return true;
    }

    window.irisAccess = {
        baseUrl,
        clear,
        initialize,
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
