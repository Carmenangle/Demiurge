import { useState } from "react";

/**
 * 粘贴凭据弹窗（v0.12）。
 *
 * 9 个渠道（Accio / AStudio / AutoClaw×2 / MonkeyCode×2 / 百智云 / MagiCrew×2）
 * 没有开放的 OAuth 登录接口，只能在浏览器里登录后把凭据复制过来。
 *
 * ## 为什么给这么长的提示
 *
 * 用户不知道该复制什么。只说"请粘贴凭据"等于没说——他要么去搜教程，要么随便贴点
 * 东西然后失败。所以这里把**具体路径**写出来（F12 → Network → 任选请求 → Cookie 整行）。
 *
 * ## 为什么不回显
 *
 * 提交后只显示"已保存 N 个字段"，**不显示内容**。凭据应该只存在于插件的数据文件里，
 * 界面上停留的每一秒都是泄露面。
 */

type Props = {
  channel: string;
  label: string;
  kind: string;
  hint: string;
  loginPage: string;
  /** 提交中 */
  busy?: boolean;
  /** 提交结果 */
  result?: { ok: boolean; message: string };
  onSubmit: (payload: string) => void;
  onClose: () => void;
};

export function PasteCredentialDialog({
  channel, label, kind, hint, loginPage, busy, result, onSubmit, onClose,
}: Props) {
  const [value, setValue] = useState("");
  const isCookie = kind === "cookie";

  return (
    <div style={{
      position: "fixed", right: 24, bottom: 24, width: 520, zIndex: 9000,
      background: "rgba(22, 22, 30, 0.97)",
      border: `1px solid ${result?.ok ? "rgba(63,191,127,0.55)" : result && !result.ok ? "rgba(224,90,90,0.55)" : "rgba(255,255,255,0.16)"}`,
      borderRadius: 14, padding: "16px 18px",
      boxShadow: "0 16px 48px rgba(0,0,0,0.55)",
      backdropFilter: "blur(16px)",
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
        <strong style={{ fontSize: 14 }}>{label} · 粘贴凭据</strong>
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

      <p style={{ fontSize: 12, lineHeight: 1.7, color: "var(--text-muted)", margin: "0 0 10px" }}>
        {hint}
      </p>
      <p style={{ fontSize: 11, color: "var(--text-muted)", margin: "0 0 12px" }}>
        登录页：<a href={loginPage} target="_blank" rel="noreferrer"
                 style={{ color: "#9db4ff" }}>{loginPage}</a>
      </p>

      <textarea
        value={value}
        onChange={(event) => setValue(event.target.value)}
        placeholder={isCookie
          ? "name=value; name2=value2  （可以直接贴带 Cookie: 前缀的整行）"
          : "sk-…  （整串 API Key）"}
        spellCheck={false}
        style={{
          width: "100%", minHeight: 92, resize: "vertical", boxSizing: "border-box",
          background: "rgba(0,0,0,0.42)", border: "1px solid rgba(255,255,255,0.12)",
          borderRadius: 9, padding: "9px 11px", fontSize: 12, lineHeight: 1.5,
          color: "#cfd6e6", fontFamily: "ui-monospace, Consolas, monospace",
        }}
      />

      {result ? (
        <p style={{
          fontSize: 12, margin: "10px 0 0", lineHeight: 1.6,
          color: result.ok ? "#7fe0ab" : "#e08a8a",
        }}>{result.message}</p>
      ) : null}

      <div style={{ display: "flex", gap: 8, marginTop: 12 }}>
        <button
          type="button"
          disabled={busy || !value.trim()}
          onClick={() => onSubmit(value)}
          style={{
            padding: "7px 18px", borderRadius: 9, fontSize: 13,
            cursor: busy || !value.trim() ? "default" : "pointer",
            opacity: busy || !value.trim() ? 0.55 : 1,
            border: "1px solid rgba(120,150,255,0.5)",
            background: "rgba(120,150,255,0.20)", color: "#c8d4ff",
          }}
        >
          {busy ? "保存中…" : "保存"}
        </button>
        <button
          type="button"
          onClick={onClose}
          style={{
            padding: "7px 14px", borderRadius: 9, fontSize: 13, cursor: "pointer",
            border: "1px solid rgba(255,255,255,0.14)",
            background: "transparent", color: "var(--text-muted)",
          }}
        >
          取消
        </button>
      </div>

      <p style={{ fontSize: 11, color: "var(--text-muted)", margin: "10px 0 0", lineHeight: 1.6 }}>
        凭据只存在插件自己的数据文件里，界面上不会再显示内容。
      </p>
    </div>
  );
}
