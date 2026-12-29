import { AlertCircle, LoaderCircle, Moon, Sun } from "lucide-react";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "./api";
import { errorText } from "./app-format";
import { Brand, PasswordField } from "./app-ui";
import { OAuthCallbackNotice, OAuthLoginButtons } from "./oauth-components";
import { PowStatus, solvePow, usePowChallenge } from "./pow-challenge";
import { SiteFooter, useSiteConfig, useSiteConfigLoaded } from "./site-config";
import { TurnstileChallenge } from "./turnstile";
import type { User } from "./types";

export function EscapeLoginPage({
  token,
  onSuccess,
  theme,
  onToggleTheme,
}: {
  token: string;
  onSuccess: (result: { user: User; tokens: { access_token: string; expires_in: number } }) => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const username = String(form.get("username") || "").trim();
    const password = String(form.get("password") || "");
    if (!username || !password) return;
    setBusy(true);
    setError(null);
    try {
      const result = await api.login(username, password, undefined, undefined, undefined, token);
      // 登录成功后立即清理地址栏中的逃生子路径，防止令牌残留在浏览器历史记录中。
      history.replaceState(null, "", "/#dashboard");
      onSuccess(result);
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth">
      <button className="icon-button theme-float" onClick={onToggleTheme} aria-label="切换主题">
        {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
      </button>
      <section className="auth-card">
        <Brand />
        <h1>应急逃生登录</h1>
        <p>此入口免除人机验证，仍需校验账号密码并受频率限制保护。</p>
        {error && (
          <div className="form-error" role="alert">
            <AlertCircle size={16} />
            {error}
          </div>
        )}
        <form onSubmit={submit}>
          <label>
            用户名
            <input name="username" autoComplete="username" placeholder="输入用户名" required />
          </label>
          <label>
            密码
            <PasswordField name="password" placeholder="输入密码" autoComplete="current-password" />
          </label>
          <button type="submit" className="primary wide" disabled={busy}>
            {busy ? "正在登录…" : "通过逃生入口登录"}
          </button>
        </form>
      </section>
      <SiteFooter />
    </div>
  );
}

export function EmailVerificationPage() {
  const [message, setMessage] = useState("正在验证邮箱…");
  const submitted = useRef(false);
  useEffect(() => {
    if (submitted.current) return;
    submitted.current = true;
    const token = new URLSearchParams(location.hash.slice(1)).get("token");
    if (!token) {
      setMessage("验证链接无效或已过期。");
      return;
    }
    api.confirmEmailVerification(token).then(
      () => setMessage("邮箱验证成功，可以关闭此页面。"),
      (error: unknown) => setMessage(errorText(error)),
    );
  }, []);
  return (
    <div className="auth">
      <section className="auth-card">
        <Brand />
        <h1>邮箱验证</h1>
        <p>{message}</p>
        <button type="button" className="primary wide" onClick={() => { location.href = "/"; }}>
          返回首页
        </button>
      </section>
      <SiteFooter />
    </div>
  );
}


function ImageCaptcha({
  operation,
  generation,
  onChange,
}: {
  operation: "login" | "register";
  generation: number;
  onChange: (value: { token: string; answer: string } | null) => void;
}) {
  const siteConfig = useSiteConfig();
  const powEnabled = siteConfig.pow_mode !== "disabled";
  const [challenge, setChallenge] = useState<{ image: string; token: string } | null>(null);
  const [answer, setAnswer] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(() => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setAnswer("");
    setLoading(true);
    setLoadError(false);
    onChange(null);
    // 仅在启用 PoW 时按需加载并计算前置算力证明；关闭时直接请求验证码，不加载任何 PoW JS。
    const requestChallenge = powEnabled
      ? solvePow("captcha", controller.signal).then((powPayload) =>
          controller.signal.aborted ? null : api.captcha(operation, powPayload),
        )
      : api.captcha(operation);
    requestChallenge.then(
      (next) => {
        if (controller.signal.aborted || !next) return;
        setChallenge(next);
        setLoading(false);
      },
      () => {
        if (controller.signal.aborted) return;
        setChallenge(null);
        setLoadError(true);
        setLoading(false);
      },
    );
  }, [operation, powEnabled, onChange]);

  useEffect(() => {
    load();
    return () => abortRef.current?.abort();
  }, [load, generation]);
  useEffect(() => {
    onChange(challenge && answer.trim() ? { token: challenge.token, answer } : null);
  }, [answer, challenge, onChange]);
  if (loading && !challenge) return <div className="muted">正在加载验证码…</div>;
  if (loadError || !challenge) {
    return (
      <div className="form-error">
        验证码加载失败，
        <button type="button" className="text-button" onClick={load}>
          点击重试
        </button>
      </div>
    );
  }
  return (
    <label>
      图形验证码
      <div className="captcha-row">
        <input
          required
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
          placeholder="请输入图片字符"
          autoComplete="off"
        />
        <button type="button" className="captcha-refresh" onClick={load} aria-label="刷新图形验证码">
          <img className="captcha-image" src={challenge.image} alt="图形验证码" />
        </button>
      </div>
    </label>
  );
}

export function AuthScreen({
  onSuccess,
  theme,
  onToggleTheme,
}: {
  onSuccess: (result: { user: User; tokens: { access_token: string; expires_in: number } }) => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}) {
  const siteConfig = useSiteConfig();
  const siteConfigLoaded = useSiteConfigLoaded();
  const [register, setRegister] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [captcha, setCaptcha] = useState<{ token: string; answer: string } | null>(null);
  const [captchaGeneration, setCaptchaGeneration] = useState(0);
  const [loginCaptchaRequired, setLoginCaptchaRequired] = useState(false);
  const [turnstileToken, setTurnstileToken] = useState<string | null>(null);
  const [turnstileGeneration, setTurnstileGeneration] = useState(0);
  const canRegister = siteConfig.registration_enabled;
  const showRegister = register && canRegister;
  // 关闭全局反机器人且无匿名 IP 限流时，后端在单用户连续登录失败超过 5 次后自动要求图形验证码。
  const showLoginAutoCaptcha =
    !showRegister && siteConfig.anti_bot_mode === "disabled" && loginCaptchaRequired;
  const showImageCaptcha = siteConfig.anti_bot_mode === "image_captcha" || showLoginAutoCaptcha;
  // PoW 作为独立速率限制层：在关闭人机验证或使用 Turnstile 时直接保护登录/注册；
  // 图形验证码模式下取图接口已校验 captcha PoW，避免重复计算两次。
  const authPowEnabled = siteConfig.pow_mode !== "disabled" && siteConfig.anti_bot_mode !== "image_captcha";
  const pow = usePowChallenge({
    operation: showRegister ? "register" : "login",
    enabled: authPowEnabled,
    active: true,
  });
  const challengeReady =
    (siteConfig.anti_bot_mode === "disabled" && pow.ready && (!showLoginAutoCaptcha || Boolean(captcha))) ||
    (siteConfig.anti_bot_mode === "image_captcha" && Boolean(captcha)) ||
    (siteConfig.anti_bot_mode === "turnstile" && Boolean(turnstileToken) && pow.ready);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!challengeReady) {
      setError(
        siteConfig.anti_bot_mode === "turnstile"
          ? "请完成人机校验"
          : showImageCaptcha
            ? "请完成图形验证码"
            : "请等待安全校验完成",
      );
      return;
    }
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const username = String(data.get("username"));
      const password = String(data.get("password"));
      onSuccess(
        showRegister
          ? await api.register(
              username,
              password,
              String(data.get("email") || ""),
              captcha || undefined,
              turnstileToken || undefined,
              pow.payload || undefined,
            )
          : await api.login(
              username,
              password,
              captcha || undefined,
              turnstileToken || undefined,
              pow.payload || undefined,
            ),
      );
    } catch (e) {
      setError(errorText(e));
      const triggeredAutoCaptcha =
        !showRegister &&
        siteConfig.anti_bot_mode === "disabled" &&
        e instanceof ApiError &&
        (e.code === "captcha_required" || e.captchaRequired);
      if (triggeredAutoCaptcha) {
        setLoginCaptchaRequired(true);
      }
      if (showImageCaptcha || triggeredAutoCaptcha) {
        // 挑战令牌一次性失效，提交失败后主动换图并清空答案，避免用户重复提交旧验证码。
        setCaptcha(null);
        setCaptchaGeneration((value) => value + 1);
      }
      if (siteConfig.anti_bot_mode === "turnstile") {
        setTurnstileToken(null);
        setTurnstileGeneration((value) => value + 1);
      }
      if (authPowEnabled) pow.retry();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth">
      <button
        type="button"
        className="auth-theme-toggle"
        onClick={onToggleTheme}
        aria-label={theme === "light" ? "切换到深色模式" : "切换到浅色模式"}
      >
        {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
      </button>
      <section className="auth-card">
        <Brand />
        <OAuthCallbackNotice authenticated={false} />
        <h1>{showRegister ? "创建账号" : "欢迎回来"}</h1>
        <p>{showRegister ? "开始集中管理你的域名资产。" : "登录后继续管理域名资产。"}</p>
        <form onSubmit={submit}>
          {showRegister && (
            <label>
              邮箱
              <input
                name="email"
                type="email"
                required={siteConfig.email_verification_enabled}
                placeholder="name@example.com"
              />
            </label>
          )}
          <label>
            用户名
            <input name="username" required minLength={3} placeholder="请输入用户名" autoComplete="username" />
          </label>
          <label>
            密码
            <PasswordField
              name="password"
              placeholder="至少 6 位字符"
              autoComplete={showRegister ? "new-password" : "current-password"}
              minLength={6}
            />
          </label>
          {siteConfig.anti_bot_mode === "disabled" && authPowEnabled && pow.state !== "verified" && (
            <PowStatus state={pow.state} onRetry={pow.retry} />
          )}
          {showImageCaptcha && (
            <ImageCaptcha
              operation={showRegister ? "register" : "login"}
              generation={captchaGeneration}
              onChange={setCaptcha}
            />
          )}
          {siteConfig.anti_bot_mode === "turnstile" && (
            <>
              <TurnstileChallenge
                key={`${showRegister ? "register" : "login"}-${turnstileGeneration}`}
                siteKey={siteConfig.turnstile_site_key}
                action={showRegister ? "register" : "login"}
                onChange={setTurnstileToken}
              />
              {authPowEnabled && pow.state !== "verified" && <PowStatus state={pow.state} onRetry={pow.retry} />}
            </>
          )}
          {error && <div className="form-error">{error}</div>}
          <button className="primary wide" disabled={busy || !siteConfigLoaded || !challengeReady}>
            {(busy || !siteConfigLoaded) && <LoaderCircle className="spin" size={17} />}
            {!siteConfigLoaded ? "正在加载站点配置…" : showRegister ? "创建并登录" : "登录"}
          </button>
        </form>
        <OAuthLoginButtons />
        {canRegister ? (
          <button
            className="auth-switch"
            onClick={() => {
              setCaptcha(null);
              setLoginCaptchaRequired(false);
              setTurnstileToken(null);
              setError(null);
              setRegister(!register);
            }}
          >
            {showRegister ? "已有账号？登录" : "没有账号？注册"}
          </button>
        ) : (
          <p className="auth-hint">当前未开放自行注册。</p>
        )}
      </section>
      <SiteFooter />
    </div>
  );
}

