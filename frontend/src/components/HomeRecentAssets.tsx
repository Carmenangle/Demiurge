// HomeRecentAssets.tsx — 首页「资产管理 / 最近新增」展示块（2026-11-17）。
// 只负责展示：加载/错误/空三态可区分 + 资产卡（缩略图、来源、入库时间）。
// 首页只做摘要：详情、打标、删除、发送等管理能力在资产库（#/assets/generations），
// 点击任意资产卡统一跳那里，不复制 RepoGallery 的复杂交互。
// 缩略图口径：thumbUrl || image_url；视频出封面 + 播放角标（不自动播放）；音频出图标占位。
import { ArrowRight, Image as ImageIcon, Music, Play } from "lucide-react";
import { useEffect, useState } from "react";
import { type Generation } from "../api/ai/rag";
import { formatLastUsed } from "../lib/repoPresentation";
import { type HomeRecentAsset, type HomeRecentAssetsState } from "../lib/useHomeRecentAssets";

type AssetMedia = "image" | "video" | "audio";

function mediaOf(gen: Generation): AssetMedia {
  return gen.mediaType === "video" || gen.mediaType === "audio" ? gen.mediaType : "image";
}

function AssetThumb({ gen, media }: { gen: Generation; media: AssetMedia }) {
  const src = gen.thumbUrl || gen.image_url;
  const [failed, setFailed] = useState(false);
  useEffect(() => { setFailed(false); }, [src]);  // 刷新换图后重置回退态
  if (media === "audio" || !src || failed) {
    return (
      <span className="home-asset-thumb is-placeholder" aria-hidden="true">
        {media === "audio" ? <Music size={22} /> : <ImageIcon size={22} />}
      </span>
    );
  }
  return (
    <span className="home-asset-thumb">
      <img src={src} alt="" loading="lazy" onError={() => setFailed(true)} />
      {media === "video" && (
        <span className="home-asset-badge" aria-hidden="true"><Play size={11} /></span>
      )}
    </span>
  );
}

function AssetCard({ asset, onOpenAsset }: { asset: HomeRecentAsset; onOpenAsset: (gen: Generation) => void }) {
  const { gen } = asset;
  return (
    <button
      type="button"
      className="home-asset-card"
      onClick={() => onOpenAsset(gen)}
      title={`在资产库中查看（${asset.sourceLabel}）`}
    >
      <AssetThumb gen={gen} media={mediaOf(gen)} />
      <span className="home-asset-source">{asset.sourceLabel}</span>
      <span className="home-asset-time">{gen.created_at ? formatLastUsed(gen.created_at) : "时间未知"}</span>
    </button>
  );
}

export function HomeRecentAssets({ state, onOpenAssets, onOpenAsset }: {
  state: HomeRecentAssetsState;
  /** 区头「全部资产」：不定位到具体资产，直接进资产库聚合页 */
  onOpenAssets: () => void;
  /** 资产卡点击（2026-11-18）：深链资产库对应组/作品界面并打开该资产详情弹窗 */
  onOpenAsset: (gen: Generation) => void;
}) {
  return (
    <section className="home-section" aria-label="资产管理">
      <div className="home-section-head">
        <h3>资产管理</h3>
        <button type="button" className="home-link-btn" onClick={onOpenAssets}>
          全部资产<ArrowRight size={13} />
        </button>
      </div>
      {state.status === "loading" && (
        <p className="home-assets-hint">正在加载最近资产…</p>
      )}
      {state.status === "error" && (
        <div className="home-assets-hint">
          <p>最近资产加载失败</p>
          <button type="button" className="home-link-btn" onClick={state.reload}>重试</button>
        </div>
      )}
      {state.status === "ready" && state.items.length === 0 && (
        <p className="home-assets-hint">暂无资产：生成的图片、视频、音频和导入的素材都会出现在这里。</p>
      )}
      {state.status === "ready" && state.items.length > 0 && (
        <div className="home-asset-grid">
          {state.items.map((asset) => (
            <AssetCard key={asset.gen.id} asset={asset} onOpenAsset={onOpenAsset} />
          ))}
        </div>
      )}
    </section>
  );
}
