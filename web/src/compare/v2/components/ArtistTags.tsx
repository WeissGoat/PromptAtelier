import { Check, FileText, RefreshCw, X } from "lucide-react";
import { useRef, useState } from "react";

import { apiGet, errorMessage } from "../../../api/client";
import type { NodeListResponse, NodeSourceFile, NodeSourceFilesResponse } from "../../../api/types";
import { matchArtistVariant, parseArtistTags } from "../artistTags";
import type { CompareArtist, VariantSpec } from "../types";
import { caption } from "../positions";

async function findArtistRef(name: string) {
  const matches: string[] = [];
  let offset = 0;
  while (true) {
    const query = new URLSearchParams({ role: "artist", q: name, offset: String(offset), limit: "100" });
    const { nodes, has_more } = await apiGet<NodeListResponse>(`/nodes?${query}`);
    for (const node of nodes) {
      if (node.name.toLowerCase() === name.toLowerCase()) matches.push(node.ref);
    }
    if (matches.length > 1) throw new Error(`有多个名为「${name}」的画风节点，无法确定要读取哪一个。`);
    if (!has_more || !nodes.length) break;
    offset += nodes.length;
  }
  if (!matches.length) throw new Error(`没有找到与「${name}」同名的画风节点。`);
  return matches[0];
}

function ArtistTagsComparison({ text, variants }: { text: string; variants: VariantSpec[] }) {
  const { prompt, rest, counts } = parseArtistTags(text);
  const entries = variants.filter((variant) => variant.role !== "baseline");
  return (
    <div className="cv2-tags-comparison">
      <section>
        <h4>提示词正文</h4>
        {prompt ? <div className="cv2-tags-text">{prompt}</div> : <span>未找到提示词正文。</span>}
        {rest.length > 0 && (
          <details className="cv2-tags-extra">
            <summary>其余原文</summary>
            <div className="cv2-tags-text">
              {rest.map((line, index) =>
                line.length > 2000 && /^\s*gen_json\s*,/i.test(line) ? (
                  <details key={index}>
                    <summary>gen_json（{line.length.toLocaleString()} 字符）</summary>
                    {line}
                  </details>
                ) : <div key={index}>{line || <br />}</div>,
              )}
            </div>
          </details>
        )}
      </section>
      <section>
        <h4>变体条目 · {entries.length}</h4>
        <p className="cv2-hint">仅核对正文。+ 项全部存在、− 项全部不存在时打勾。</p>
        {!entries.length && <span className="cv2-hint">当前没有变体。</span>}
        {entries.map((variant) => {
          const { changes, matched } = matchArtistVariant(counts, variant.promptDiff);
          const regex = variant.promptDiff?.regexReplaces ?? [];
          const positions = variant.promptDiff?.positionEdits ?? [];
          const passed = changes.filter((change) => change.ok).length;
          return (
            <article className="cv2-tags-entry" key={variant.id}>
              <div className="cv2-tags-entry-heading">
                <strong>{variant.name}{variant.visible === false && "（已隐藏）"}</strong>
                {matched && !regex.length && !positions.length ? (
                  <span className="cv2-tags-match"><Check size={15} /> 已匹配</span>
                ) : changes.length && counts.size ? (
                  <span className="cv2-hint">{passed}/{changes.length} 项符合</span>
                ) : null}
              </div>
              <div className="cv2-badges-wrap">
                {changes.map(({ tag, added, ok }, index) => {
                  const problem = counts.size && !ok ? (added ? "缺少" : "仍在") : "";
                  return (
                    <span className={`cv2-badge ${added ? "added" : "removed"}`} key={index}>
                      {added ? "+" : "−"}{tag}{problem && <b> · {problem}</b>}
                    </span>
                  );
                })}
                {regex.map((rule, index) => (
                  <span className="cv2-badge muted" key={index}>正则（未核对） {rule.pattern} → {rule.replacement}</span>
                ))}
                {positions.map((op, i) => <span className="cv2-badge position" key={"pos" + i} title={op.block.join(", ")}>
                  {op.op === "move" ? "移动" : "新增"} {op.block.length} 词 · {caption(op.to)}
                </span>)}
                {!changes.length && !regex.length && !positions.length && <span className="cv2-hint">无正文增删项</span>}
              </div>
            </article>
          );
        })}
      </section>
    </div>
  );
}

export function ArtistTags({ artist, variants = [] }: { artist: CompareArtist; variants?: VariantSpec[] }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef(0);
  const [file, setFile] = useState<NodeSourceFile | null>(null);
  const [error, setError] = useState("");
  const loading = !file && !error;

  async function load() {
    const id = ++request.current;
    setFile(null);
    setError("");
    try {
      const ref = artist.nodeRef?.trim() || await findArtistRef(artist.name.trim());
      const result = await apiGet<NodeSourceFilesResponse>(`/nodes/source-files?${new URLSearchParams({ ref })}`);
      const tags = result.files.find((item) => item.name.toLowerCase() === "tags.txt");
      if (!tags) throw new Error(`此画风节点没有可读取的 tags.txt（${ref}）。`);
      if (id === request.current) setFile(tags);
    } catch (err) {
      if (id === request.current) setError(errorMessage(err));
    }
  }

  return (
    <>
      <button className="cv2-btn secondary compact cv2-tags-trigger" type="button" aria-haspopup="dialog"
        title="查看当前画风节点的 tags.txt" onClick={() => {
          dialog.current?.showModal();
          void load();
        }}>
        <FileText size={13} /> tags.txt
      </button>
      <dialog ref={dialog} className="cv2-tags-dialog" aria-labelledby="cv2-tags-title"
        onKeyDown={(event) => event.stopPropagation()}>
        <header className="cv2-modal-header">
          <h3 id="cv2-tags-title"><FileText size={16} /> 画风节点 · tags.txt</h3>
          <button type="button" className="cv2-icon-btn" aria-label="关闭" onClick={() => dialog.current?.close()}>
            <X size={16} />
          </button>
        </header>
        <div className="cv2-modal-body">
          <strong>{artist.name}</strong>
          {loading && <span role="status">正在读取 tags.txt…</span>}
          {error && <span role="alert">{error}</span>}
          {file && <>
            <span className="cv2-hint">{file.path}</span>
            {file.text.trim() ? (
              <ArtistTagsComparison text={file.text} variants={variants} />
            ) : <span>tags.txt 为空。</span>}
          </>}
        </div>
        <footer className="cv2-modal-footer">
          <button className="cv2-btn secondary" type="button" disabled={loading} onClick={load}>
            <RefreshCw size={14} /> 重新读取
          </button>
        </footer>
      </dialog>
    </>
  );
}
