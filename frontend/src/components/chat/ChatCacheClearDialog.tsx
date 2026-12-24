import { buildSettingsHash } from "../../lib/viewRouting";
import { MOBILE_PROFILE } from "../../lib/mobileProfile";
import { useOverlayRoute } from "../../lib/overlayRoute";
import { AlertModal, ConfirmModal } from "../Modal";

interface Props {
  workName: string;
  mobile: boolean;
  busy: boolean;
  error: string;
  onConfirm: () => void;
  onClose: () => void;
}

export function ChatCacheClearDialog({ workName, mobile, busy, error, onConfirm, onClose }: Props) {
  useOverlayRoute(mobile ? "chat-clear-cache" : null, onClose);
  if (error) {
    const goToSync = () => {
      onClose();
      const target = buildSettingsHash("sync");
      if (mobile) window.location.replace(target);
      else window.location.hash = target;
    };
    return <AlertModal
      title="清除缓存失败"
      message={<span className="chat-clear-cache-message" role="alert">{error}</span>}
      onClose={onClose}
      actions={MOBILE_PROFILE && error.startsWith("联机模式：") ? [
        { label: "知道了", onClick: onClose },
        { label: "离线资源同步", primary: true, onClick: goToSync },
      ] : undefined}
    />;
  }
  return <ConfirmModal
    title="清除缓存"
    message={<span className="chat-clear-cache-message">
      {busy ? "正在清除当前作品的缓存…" : `清空「${workName}」的对话，并删除该作品上传的参考图。已生成的图片和知识库内容会保留。`}
    </span>}
    danger
    busy={busy}
    onConfirm={onConfirm}
    onCancel={onClose}
  />;
}
