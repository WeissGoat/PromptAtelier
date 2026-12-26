import { postFrequency, type FrequencyImage } from "./recipeModel";

self.onmessage = (event: MessageEvent<FrequencyImage[]>) => {
  self.postMessage(postFrequency(event.data));
};
