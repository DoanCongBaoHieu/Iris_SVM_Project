const API_BASE_URL = irisAccess.baseUrl;
const guestButton = document.getElementById("guest-login-button");
const loginButton = document.getElementById("login-button");
const usernameInput = document.getElementById("login-username");
const passwordInput = document.getElementById("login-password");
const loginError = document.getElementById("login-error");
const togglePasswordButton = document.getElementById("toggle-password");
const loginPuppy = document.getElementById("login-puppy");


function updatePuppyState() {
    const shouldCoverEyes =
        passwordInput.type === "password" && passwordInput.value.length > 0;

    loginPuppy.classList.toggle("is-covering", shouldCoverEyes);
}


passwordInput.addEventListener("input", updatePuppyState);
passwordInput.addEventListener("blur", updatePuppyState);

togglePasswordButton.addEventListener("click", () => {
    const showPassword = passwordInput.type === "password";
    passwordInput.type = showPassword ? "text" : "password";
    togglePasswordButton.textContent = showPassword ? "Ẩn" : "Hiện";
    togglePasswordButton.setAttribute("aria-label", showPassword ? "Ẩn mật khẩu" : "Hiện mật khẩu");
    togglePasswordButton.setAttribute("aria-pressed", String(showPassword));
    updatePuppyState();
    passwordInput.focus();
});


function showLoginError(message) {
    loginError.textContent = message;
    loginError.classList.add("show");
}


function hideLoginError() {
    loginError.textContent = "";
    loginError.classList.remove("show");
}


async function login() {
    if (loginButton.disabled) return;
    if (irisAccess.sso) {
        irisAccess.beginSSO();
        return;
    }
    hideLoginError();

    const username = usernameInput.value.trim();
    const password = passwordInput.value;

    if (!username || !password) {
        showLoginError("Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.");
        return;
    }

    loginButton.disabled = true;
    guestButton.disabled = true;
    loginButton.textContent = "Đang đăng nhập...";

    try {
        const response = await fetch(`${API_BASE_URL}/login`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                username: username,
                password: password
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(
                data.detail || "Tên đăng nhập hoặc mật khẩu không đúng."
            );
        }

        irisAccess.startMember(data.access_token);
        window.location.replace("index.html");

    } catch (error) {
        console.error("Lỗi đăng nhập:", error);

        showLoginError(
            error.message || "Không thể kết nối đến máy chủ."
        );

    } finally {
        loginButton.disabled = false;
        guestButton.disabled = false;
        loginButton.textContent = "Đăng nhập";
    }
}


loginButton.addEventListener("click", login);

guestButton.addEventListener("click", () => {
    irisAccess.startGuest();
    window.location.replace("index.html");
});

// Cho phép nhấn Enter để đăng nhập
[usernameInput, passwordInput].forEach(input => {
    input.addEventListener("keydown", event => {
        if (event.key === "Enter") {
            login();
        }
    });
});
const signupLink = document.getElementById("signup-link");

async function prepareLogin() {
    const failed = new URLSearchParams(location.search).get("login") === "failed";
    if (failed) showLoginError("Không thể hoàn tất đăng nhập. Vui lòng thử lại.");
    try {
        const sso = await irisAccess.loadMode();
        if (sso) {
            signupLink.href = API_BASE_URL + "/auth/sso/login?register=true";
            signupLink.addEventListener("click", event => {
                event.preventDefault();
                irisAccess.beginSSO(true);
            });
            if (!failed && !irisAccess.isGuest() && await irisAccess.initialize()) {
                location.replace("index.html");
                return;
            }
        } else {
            document.querySelectorAll("[data-local-login]").forEach(field => field.classList.remove("hidden"));
        }
        signupLink.classList.remove("hidden");
        document.getElementById("signup-prompt").classList.remove("hidden");
        loginButton.disabled = false;
    } catch {
        showLoginError("Không thể kết nối để đăng nhập. Bạn vẫn có thể truy cập với tư cách khách.");
    }
}

prepareLogin();
