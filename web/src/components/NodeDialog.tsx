import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

/** 让浏览器负责焦点约束、关闭后归还焦点，避免弹窗被三栏中的滚动区域裁切。 */
export function NodeDialog({ label, className, children, onClose, childOpen = false }: {
  label: string;
  className: string;
  children: ReactNode;
  onClose: () => void;
  childOpen?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = ref.current!;
    if (element.showModal) element.showModal();
    else element.setAttribute("open", "");
    return () => { element.close?.(); };
  }, []);
  return createPortal(
    <dialog
      aria-label={label}
      className={`node-dialog ${className}`}
      onCancel={(event) => {
        event.preventDefault();
        if (!childOpen) onClose();
      }}
      onClick={(event) => {
        if (event.target !== event.currentTarget || childOpen) return;
        const box = event.currentTarget.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) onClose();
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          if (!childOpen) {
            event.stopPropagation();
            onClose();
          }
        }
      }}
      ref={ref}
    >
      {children}
    </dialog>,
    document.body,
  );
}
