import { isLoopbackUrl, replaceLoopbackHost } from "../../lib/loopbackUrl";

export function LoopbackFix({ baseUrl, lanIp, onPick }: {
  baseUrl: string; lanIp: string; onPick: (url: string) => void;
}) {
  const ip = lanIp.trim();
  if (!ip || !isLoopbackUrl(baseUrl)) return null;
  const fixed = replaceLoopbackHost(baseUrl, ip);
  return (
    <div className="model-loopback-fix field-hint">
      <span>回环地址指执行请求的电脑。服务在手机上运行时，可改用手机局域网地址：</span>
      <div className="model-loopback-action">
        <code>{fixed}</code>
        <button className="btn" type="button" onClick={() => onPick(fixed)}>用这个地址</button>
      </div>
    </div>
  );
}
