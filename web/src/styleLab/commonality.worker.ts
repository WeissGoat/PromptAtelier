import type { ImageRecord } from "./api";
import { analyzeCommonality } from "./commonality";

self.onmessage = (event: MessageEvent<ImageRecord[]>) => {
  self.postMessage(analyzeCommonality(event.data));
};
