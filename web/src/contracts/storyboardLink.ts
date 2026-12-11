export function frameHash(contract: string, view: "contract" | "board", frame = "") {
  const query = new URLSearchParams({ contract, view });
  if (frame) query.set("frame", frame);
  return `#/agent?${query}`;
}

export function frameTarget() {
  const [route, search] = window.location.hash.split("?");
  const params = new URLSearchParams(search);
  const contract = params.get("contract");
  const view = params.get("view");
  return route === "#/agent" && contract && (view === "board" || view === "contract")
    ? { contract, view, frame: params.get("frame") }
    : null;
}
