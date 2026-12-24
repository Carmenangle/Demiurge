import { useState } from "react";

/**
 * 渠道登录小窗（v0.8）。
 *
 * ## 它解决什么
 *
 * 浏览器只在**用户点击后的短暂窗口**（transient activation，约 5 秒）内允许 `window.open`。
 * 如果等后端把 URL 算完再开，手势早已过期，弹窗会被拦截器拒掉——用户看到的就是"点了没反应"。
 * 所以流程必须是：**点击 → 立刻开窗 → 再等 URL**。
 *
 * ## 为什么要显示真实地址
 *
 * 被拦截时（用户装了拦截器、或系统不允许弹窗），窗口会开不出来。这时**把 URL 明文摆在
 * 界面上**，用户能自己复制到浏览器——否则只能看到一个"登录失败"却不知道去哪登录。
 *
 * ## 什么时候关
 *
 * 后端轮询到 `done`/`failed` 才关；用户也可以手动关。**绝不**在点击后立刻关——
 * 那样用户还没来得及登录。
 */

type Props = {
  /** 登录目标地址（后端算好后传进来）。 */
  url: string;
  /** 当前状态：等待登录 / 短信两步（要手机号或验证码）/ 成功 / 失败。 */
  state: "pending" | "need_phone" | "need_code" | "done" | "failed";
  /** 失败原因或成功信息。 */
  message?: string;
  /** 关闭回调。 */
  onClose: () => void;
  /** 复制地址。 */
  onCopy: () => void;
  /** 短信两步：提交手机号或验证码（P0-2）。缺省时那两种状态只显示说明。 */
  onSubmitStep?: (step: "phone" | "code", value: string) => void;
  /** 短信两步进行中。 */
  submitting?: boolean;
  /** 打码手机号（`138****1234`），只用于"已发送至 …"的提示。 */
  maskedPhone?: string;
  externalOnTap?: boolean;
};

export function LoginPopup({
  url, state, message, onClose, onCopy, onSubmitStep, submitting, maskedPhone, externalOnTap,
}: Props) {
  const [copied, setCopied] = useState(false);
  const [input, setInput] = useState("");

  const success = state === "done";
  const failed = state === "failed";
  /** 短信两步：这一屏要用户输入手机号或验证码。 */
  const needsInput = state === "need_phone" || state === "need_code";
  const inputLabel = state === "need_phone" ? "手机号" : "短信验证码";
  const inputPlaceholder = state === "need_phone" ? "11 位手机号" : "收到短信后填入验证码";

  return (
    /* 固定在右下角：不遮挡 Demiurge 主界面，用户还能看到后面在干什么。 */
    <div className="plugin-login-popup" style={{
      position: "fixed", right: 24, bottom: 24, width: 420, zIndex: 9000,
      background: "rgba(22, 22, 30, 0.96)",
      border: `1px solid ${success ? "rgba(63,191,127,0.55)" : failed ? "rgba(224,90,90,0.55)" : "rgba(255,255,255,0.16)"}`,
      borderRadius: 14, padding: "16px 18px",
      boxShadow: "0 16px 48px rgba(0,0,0,0.55)",
      backdropFilter: "blur(16px)",
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
        <span style={{
          width: 8, height: 8, borderRadius: 999,
          background: success ? "#3fbf7f" : failed ? "#e05a5a" : "#d09a2a",
          boxShadow: "0 0 8px currentColor",
        }} />
        <strong style={{ fontSize: 14 }}>
          {success ? "登录成功"
            : failed ? "登录失败"
            : state === "need_phone" ? "填写手机号"
            : state === "need_code" ? "填写验证码"
            : "等待登录完成"}
        </strong>
        <button
          type="button"
          onClick={onClose}
          style={{
            marginLeft: "auto", border: "none", background: "transparent",
            color: "var(--text-muted)", cursor: "pointer", fontSize: 16, lineHeight: 1,
          }}
          aria-label="关闭"
        >
          ×
        </button>
      </div>

      {message ? (
        <p style={{
          fontSize: 12, lineHeight: 1.6, margin: "0 0 10px",
          color: failed ? "#e08a8a" : "var(--text-muted)",
        }}>{message}</p>
      ) : null}

      {/* 短信两步（P0-2）：这类渠道不是"打开网页等回调"就完事，中间必须由用户
          提供手机号、再提供验证码。没有这一屏，前端只能把 need_phone 当普通
          pending 一直轮询到超时，用户看到的是"卡住了"。 */}
      {needsInput ? (
        <>
          {state === "need_code" && maskedPhone ? (
            <p style={{ fontSize: 12, color: "var(--text-muted)", margin: "0 0 8px", lineHeight: 1.6 }}>
              验证码已发送至 {maskedPhone}。
            </p>
          ) : null}
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              value={input}
              onChange={(event) => setInput(event.target.value)}
              placeholder={inputPlaceholder}
              aria-label={inputLabel}
              inputMode={state === "need_phone" ? "tel" : "numeric"}
              autoComplete="off"
              disabled={submitting}
              onKeyDown={(event) => {
                if (event.key !== "Enter" || submitting || !onSubmitStep) return;
                const value = input.trim();
                if (!value) return;
                onSubmitStep(state === "need_phone" ? "phone" : "code", value);
                setInput("");
              }}
              style={{
                flex: 1, minWidth: 0, padding: "8px 10px", borderRadius: 8, fontSize: 13,
                border: "1px solid rgba(255,255,255,0.16)",
                background: "rgba(0,0,0,0.35)", color: "#cfd6e6",
              }}
            />
            <button
              type="button"
              disabled={submitting || !onSubmitStep || !input.trim()}
              onClick={() => {
                if (!onSubmitStep) return;
                const value = input.trim();
                if (!value) return;
                onSubmitStep(state === "need_phone" ? "phone" : "code", value);
                setInput("");
              }}
              style={{
                flex: "0 0 auto", padding: "8px 14px", borderRadius: 8, fontSize: 12,
                cursor: submitting || !input.trim() ? "default" : "pointer",
                border: "1px solid rgba(120,150,255,0.55)",
                background: "rgba(120,150,255,0.20)", color: "#c8d4ff",
                opacity: submitting ? 0.6 : 1,
              }}
            >
              {submitting ? "提交中…" : state === "need_phone" ? "发送验证码" : "提交"}
            </button>
          </div>
          <p style={{ fontSize: 11, color: "var(--text-muted)", margin: "10px 0 0", lineHeight: 1.6 }}>
            {state === "need_phone"
              ? "提交后会向这个号码发送短信验证码。号码与验证码只用于本次登录，不做记录。"
              : "验证码会直接交给上游校验，这里不留存。"}
          </p>
        </>
      ) : null}

      {!success && !failed && !needsInput ? (
        <>
          <p style={{ fontSize: 12, color: "var(--text-muted)", margin: "0 0 8px", lineHeight: 1.6 }}>
            {externalOnTap ? "用系统浏览器完成授权，再返回本页。" : "已经尝试打开浏览器。如果没弹出窗口，请复制下面的地址手动打开："}
          </p>
          {externalOnTap && /^https:\/\//i.test(url) && (
            <a className="btn primary" href={`/open-pool-login?url=${encodeURIComponent(url)}`}>
              打开系统浏览器
            </a>
          )}
          <div style={{
            display: "flex", gap: 8, alignItems: "flex-start",
          }}>
            <code style={{
              flex: 1, minWidth: 0, fontSize: 11, lineHeight: 1.5,
              background: "rgba(0,0,0,0.4)", border: "1px solid rgba(255,255,255,0.1)",
              borderRadius: 8, padding: "8px 10px", wordBreak: "break-all",
              maxHeight: 96, overflowY: "auto",
              fontFamily: "ui-monospace, Consolas, monospace", color: "#cfd6e6",
            }}>{url || "正在生成登录地址…"}</code>
            <button
              type="button"
              disabled={!url}
              onClick={() => { onCopy(); setCopied(true); window.setTimeout(() => setCopied(false), 1500); }}
              style={{
                flex: "0 0 auto", padding: "8px 12px", borderRadius: 8, fontSize: 12,
                cursor: url ? "pointer" : "default",
                border: "1px solid rgba(255,255,255,0.16)",
                background: "rgba(255,255,255,0.06)", color: "var(--text-muted)",
              }}
            >
              {copied ? "已复制" : "复制"}
            </button>
          </div>
          <p style={{ fontSize: 11, color: "var(--text-muted)", margin: "10px 0 0", lineHeight: 1.6 }}>
            登录成功后这个提示会自动关闭。
          </p>
        </>
      ) : null}

      {success ? (
        <p style={{ fontSize: 12, color: "var(--text-muted)", margin: 0, lineHeight: 1.6 }}>
          {/* 🔴 这句话由调用方按**真实入池结果 + 渠道能力**决定说什么（P0-1/P1-2）。
              这里不写死"账号已加入号池"——早先正是这句 unconditional 文案，
              让"凭据被丢弃"和"存了但还不能聊天"两种情况看起来都像成功。 */}
          {message || "账号已加入号池。可以到「账号池」页查看。"}
        </p>
      ) : null}
    </div>
  );
}
