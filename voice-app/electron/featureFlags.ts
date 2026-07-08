/**
 * Feature flags.
 *
 * features.localModels gates the optional offline path (whisper.cpp / local LLM).
 * Defaults to false so the app runs cloud-only (Groq) out of the box; a future
 * setting can flip it on. All guard sites check features.localModels at runtime.
 */

export const features = {
  localModels: false,
}
