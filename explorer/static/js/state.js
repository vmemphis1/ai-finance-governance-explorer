export const state = {
  activeQuestionId: null,
  builder: null,
  builderMode: 'guided',
  builderSparql: null,
  chat: {
    messages: [],
    selectedMessageId: null,
    engine: null,
    model: '',
    ollamaUrl: 'http://127.0.0.1:11434',
    localUrl: 'http://127.0.0.1:1234/v1',
    localModel: '',
    status: null,
  },
};

/** Merge a patch into shared application state. */
export function setState(patch) {
  Object.assign(state, patch);
}
