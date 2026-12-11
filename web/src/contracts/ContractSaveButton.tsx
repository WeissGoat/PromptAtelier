import { createTwoFilesPatch } from "diff";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { SaveDiffContent } from "../components/NodeSaveDiffDialog";
import type { EditChange } from "./EditDiff";

type Props = {
  title: string;
  changes: EditChange[];
  disabled: boolean;
  onSave(): Promise<void>;
  children: ReactNode;
  className?: string;
};

export function ContractSaveButton({ title, changes, disabled, onSave, children, className }: Props) {
  const [preview, setPreview] = useState<ReturnType<typeof snapshot> | null>(null);
  const [saving, setSaving] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const changed = changes.filter(change => change.before !== change.after);

  function snapshot() {
    return {
      commit: onSave,
      files: changed.map(({ label, before, after }) => ({
        path: label, relative: label, changed: true, after_text: after,
        diff: createTwoFilesPatch(label, label, before, after),
      })),
    };
  }

  useEffect(() => {
    if (preview && dialog.current && !dialog.current.open) {
      if (dialog.current.showModal) dialog.current.showModal();
      else dialog.current.setAttribute("open", "");
    }
  }, [preview]);

  async function confirm() {
    if (!preview || saving || disabled) return;
    setSaving(true);
    try {
      await preview.commit();
    } finally {
      setSaving(false);
      setPreview(null);
    }
  }

  return <>
    <button className={className} disabled={disabled || !changed.length} onClick={() => setPreview(snapshot())} type="button">{children}</button>
    {preview && <dialog ref={dialog} className="node-save-dialog ct-save-dialog" aria-label={title}
      onCancel={event => { event.preventDefault(); if (!saving) setPreview(null); }}>
      <SaveDiffContent title={title} files={preview.files} busy={saving} disabled={disabled}
        summary={disabled && !saving ? "请返回编辑器重新核对当前版本" : `${preview.files.length} 项修改`}
        confirmLabel="确认保存" fullTextLabel="保存后的完整内容"
        onCancel={() => setPreview(null)} onConfirm={() => void confirm()} />
    </dialog>}
  </>;
}
