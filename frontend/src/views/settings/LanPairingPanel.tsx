import { useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "../../api/client";

type Device = { id: string; name: string };
type Status = { listening: boolean; host: string; addresses: string[]; requests: Device[]; devices: Device[] };

export function PcPairingPanel() {
  const [status, setStatus] = useState<Status>();
  const [qr, setQr] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [expires, setExpires] = useState(0);
  const [host, setHost] = useState("");
  const read = () => apiGet<Status>("/pairing/status", 3500).then(setStatus);
  useEffect(() => {
    void read().catch(() => {});
    const timer = window.setInterval(() => {
      void read().catch(() => {});
      if (expires && Date.now() >= expires * 1000) setQr("");
    }, 1600);
    return () => window.clearInterval(timer);
  }, [expires]);
  const action = async (verb: "invite" | "approve" | "revoke" | "stop", id?: string) => {
    setBusy(true);
    setError("");
    try {
      const result = await apiPost<{ qr?: string; expires?: number }>(`/pairing/${verb}`,
        verb === "invite" ? { host: host || status?.host || "" } : id ? { id } : {}, 8000);
      if (result.qr) {
        const { default: qrcode } = await import("qrcode");
        setQr(await qrcode.toDataURL(result.qr, { width: 300, errorCorrectionLevel: "M" }));
        setExpires(result.expires ?? 0);
      } else if (verb === "approve" || verb === "stop") {
        setQr("");
      }
      await read();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return <section className="settings-section">
    <h4>连接手机</h4>
    <p className="field-hint">手机与电脑连同一 Wi‑Fi。生成二维码会开启加密局域网服务；扫码后还需在这台电脑确认。手机可使用电脑上的作品与会话。</p>
    {(status?.addresses?.length ?? 0) > 1 && <label className="field">
      <span>电脑有多个网络地址；扫码不通时可选 Wi‑Fi 地址</span>
      <select value={host || status?.host || status?.addresses[0]} onChange={(e) => setHost(e.target.value)}>
        {status?.addresses.map((address) => <option value={address} key={address}>{address}</option>)}
      </select>
    </label>}
    <button className="btn primary" disabled={busy} onClick={() => void action("invite")}>生成配对二维码</button>
    {status?.listening && <button className="btn" disabled={busy} onClick={() => void action("stop")}>关闭局域网服务</button>}
    {qr && <figure style={{ margin: "12px 0" }}><img src={qr} width={300} height={300} style={{ maxWidth: "100%", height: "auto" }} alt="Demiurge 一次性设备配对二维码" /><figcaption>3 分钟内有效，只配对一台设备。请勿转发。</figcaption></figure>}
    {status?.requests.map((device) => <p key={device.id}>
      {device.name} 请求访问作品与会话 <button className="btn primary" disabled={busy} onClick={() => void action("approve", device.id)}>确认配对</button>
    </p>)}
    {!!status?.devices.length && <h5>已配对设备</h5>}
    {status?.devices.map((device) => <p key={device.id}>
      {device.name} <button className="btn" disabled={busy} onClick={() => void action("revoke", device.id)}>撤销授权</button>
    </p>)}
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function PhonePairingPanel() {
  const [name, setName] = useState("Android 手机");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const media = useRef<MediaStream | null>(null);
  const owner = useRef(true);
  const [camera, setCamera] = useState(false);
  const stop = () => {
    controller.current?.abort();
    for (const track of media.current?.getTracks() || []) track.stop();
    media.current = null;
  };
  useEffect(() => {
    owner.current = true;
    return () => { owner.current = false; stop(); };
  }, []);

  const decode = async (canvas: HTMLCanvasElement) => {
    const { default: jsQR } = await import("jsqr");
    if (!canvas.width || !canvas.height) return "";
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) return "";
    return jsQR(ctx.getImageData(0, 0, canvas.width, canvas.height).data, canvas.width, canvas.height)?.data || "";
  };

  const pair = async (qr: string, signal: AbortSignal) => {
    if (!qr) throw new Error("没有识别到二维码，可重新对准或选择截图。");
    const data = await apiPost<{ id: string; proof: string }>("/mobile/pairing/request", { qr, name }, 9000, signal);
    setMessage("已发出申请，请在电脑上点「确认配对」。");
    const deadline = Date.now() + 180_000;
    while (!signal.aborted && Date.now() < deadline) {
      const result = await apiPost<{ state: string }>("/mobile/pairing/collect", { qr, ...data }, 9000, signal);
      if (result.state === "approved") {
        window.location.reload();
        return;
      }
      await new Promise((resolve) => window.setTimeout(resolve, 1250));
    }
    if (!signal.aborted) throw new Error("配对已超时，请重新生成二维码。");
  };

  const run = async (scan: (signal: AbortSignal) => Promise<string>) => {
    stop();
    const ac = new AbortController();
    controller.current = ac;
    setBusy(true);
    setMessage("");
    try {
      const qr = await scan(ac.signal);
      if (ac.signal.aborted) return;
      for (const track of media.current?.getTracks() || []) track.stop();
      media.current = null;
      setCamera(false);
      await pair(qr, ac.signal);
    } catch (e) {
      if (!ac.signal.aborted) setMessage((e as Error).message || "无法使用相机，可改用二维码截图。");
    } finally {
      if (owner.current && controller.current === ac) {
        stop();
        setCamera(false);
        setBusy(false);
      }
    }
  };

  const choose = (file: File) => void run(async () => {
    if (file.size > 20_000_000) throw new Error("截图过大，请选择 20 MB 以内的图片。");
    const image = await createImageBitmap(file);
    try {
      const canvas = document.createElement("canvas");
      const scale = Math.min(1, 1600 / Math.max(image.width, image.height));
      canvas.width = Math.round(image.width * scale);
      canvas.height = Math.round(image.height * scale);
      canvas.getContext("2d")?.drawImage(image, 0, 0, canvas.width, canvas.height);
      return await decode(canvas);
    } finally {
      image.close();
    }
  });

  const scanCamera = () => void run(async (signal) => {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("相机不可用，请改用二维码截图。");
    setCamera(true);
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
    if (signal.aborted) { stream.getTracks().forEach((track) => track.stop()); return ""; }
    media.current = stream;
    const element = video.current;
    if (!element) throw new Error("相机预览无法启动，请改用截图。");
    element.srcObject = stream;
    await element.play();
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    const deadline = Date.now() + 60_000;
    while (ctx && !signal.aborted && Date.now() < deadline) {
      const scale = Math.min(1, 900 / Math.max(1, element.videoWidth));
      canvas.width = Math.round(element.videoWidth * scale);
      canvas.height = Math.round(element.videoHeight * scale);
      if (canvas.width && canvas.height) {
        ctx.drawImage(element, 0, 0, canvas.width, canvas.height);
        const qr = await decode(canvas);
        if (qr) return qr;
      }
      await new Promise((resolve) => window.setTimeout(resolve, 220));
    }
    return "";
  });

  return <div style={{ marginBottom: 14 }}>
    <p className="field-hint">在电脑点「生成配对二维码」，用手机扫码，再回电脑确认。不需要填写 IP 或令牌。</p>
    <label className="field"><span>这台手机的名称</span><input maxLength={48} value={name} onChange={(event) => setName(event.target.value)} /></label>
    <button className="btn primary" disabled={busy} onClick={scanCamera}>扫码连接</button>
    <button className="btn" disabled={busy} onClick={() => fileInput.current?.click()}>选二维码截图</button>
    {busy && <button className="btn" onClick={() => {
      stop(); controller.current = null; setCamera(false); setBusy(false); setMessage("");
    }}>取消</button>}
    <input hidden ref={fileInput} type="file" accept="image/*" onChange={(event) => {
      const file = event.target.files?.[0]; event.target.value = ""; if (file) choose(file);
    }} />
    <video ref={video} hidden={!camera} muted playsInline style={{ display: camera ? "block" : "none", width: "100%", maxHeight: 360 }} />
    {message && <p role="status">{message}</p>}
  </div>;
}
