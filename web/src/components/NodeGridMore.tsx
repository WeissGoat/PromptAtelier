import { useEffect, useRef } from "react";

export function NodeGridMore({ count, onMore }: { count: number; onMore: () => void }) {
  const sentinel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const element = sentinel.current;
    if (!element || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) {
        observer.disconnect();
        onMore();
      }
    }, { rootMargin: "180px" });
    observer.observe(element);
    return () => observer.disconnect();
  }, [onMore]);
  return <button className="node-more" onClick={onMore} ref={sentinel} type="button">加载更多 · 还剩 {count} 个</button>;
}
