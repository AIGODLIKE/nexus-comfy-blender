/*
 * TypeScript declarations for the Nexus UI Web page SDK.
 *
 * The SDK itself is injected by the host into every local plugin page; this
 * file only describes it. Copy it next to your page sources (or add it to
 * `types` in tsconfig) to get editor completion and type checking for
 * `window.acquireNexusWebUI()` and the optional framework adapters.
 *
 * Resource IO's types live in the sibling nexus-resource-io.d.ts (split out
 * to stay under the file-length budget, mirroring the nexus-resource-kit.js
 * / nexus-resource-io.js split); copy both files together -- everything is
 * re-exported below.
 */

import type { NexusResourceIO, WebUICancelledOutcome, WebUIDestinationRef, WebUIExternalFilesAPI, WebUIExternalFilesImportEvent, WebUIImportReceiptRecord, WebUIPickFilesOptions, WebUIResourceOperationEnvelope, WebUISaveCommitItem, WebUISaveCommitOutcome, WebUISaveTargetOptions } from './nexus-resource-io';
export * from './nexus-resource-io';

export type WebUIJSONValue =
  | null
  | boolean
  | number
  | string
  | WebUIJSONValue[]
  | { [key: string]: WebUIJSONValue };

/** Wire error surfaced by every rejected SDK promise. */
export interface WebUIError extends Error {
  name: 'WebUIError';
  /** Stable wire error code, e.g. 'permission_denied', 'resync_required'. */
  code: string;
  retryable?: boolean;
  debugId?: string;
}

export interface WebUIRequestOptions {
  /** Wait for an individual request response in milliseconds. Default 5000. */
  timeoutMs?: number;
  /** Extra automatic retries for pure reads (get/describe). 0-3, default 2. */
  retryAttempts?: number;
}

/** Sort by a field ascending, or provide an explicit field/direction pair. */
export type WebUIStateSortEntry =
  | string
  | { field: string; direction: 'asc' | 'desc' };

export interface WebUIStateQuery {
  fields?: readonly string[];
  filter?: Record<string, WebUIJSONValue>;
  sort?: readonly WebUIStateSortEntry[];
  limit?: number;
  cursor?: string | null;
  /** Detail states: single target id, e.g. 'obj:1024'. */
  id?: string;
  /** Detail states: batch lookup. */
  ids?: readonly string[];
  sceneId?: string;
  viewLayerId?: string;
  [extra: string]: WebUIJSONValue | readonly WebUIStateSortEntry[] | undefined;
}

export interface WebUIListSnapshot<TItem = Record<string, WebUIJSONValue>> {
  snapshotRevision: number;
  items: TItem[];
  ids?: string[];
  truncated?: boolean;
  nextCursor?: string | null;
  [extra: string]: WebUIJSONValue | TItem[] | undefined;
}

export interface WebUIItemSnapshot<TItem = Record<string, WebUIJSONValue>> {
  snapshotRevision: number;
  item: TItem | null;
  [extra: string]: WebUIJSONValue | TItem | undefined;
}

export type WebUISnapshot = WebUIListSnapshot | WebUIItemSnapshot;

/** Result envelope from state.get; stateRef is an opaque guard for blender.* states. */
export interface WebUIStateGetResult {
  canonicalKey: string;
  snapshot: WebUISnapshot;
  stateRef?: string;
}

export interface WebUISubscriptionMeta {
  canonicalKey: string | null;
  subscriptionId: string | null;
  /** Present when the subscription died with an error frame. */
  error?: WebUIError;
}

export type WebUIStateCallback<TSnapshot = WebUISnapshot> = (
  snapshot: TSnapshot | null,
  meta: WebUISubscriptionMeta,
) => void;

export interface WebUIReleaseResult {
  released: boolean;
}

export interface WebUIReleasable {
  release(options?: WebUIRequestOptions): Promise<{ unsubscribed: boolean }>;
  unsubscribe(options?: WebUIRequestOptions): Promise<{ unsubscribed: boolean }>;
}

export interface WebUISubscriptionHandle<TSnapshot = WebUISnapshot> extends WebUIReleasable {
  readonly subscriptionId: string | null;
  readonly canonicalKey: string | null;
  getSnapshot(): TSnapshot | null;
}

export interface WebUIEventMeta {
  name: string;
  subscriptionId: string;
  /** True when the host dropped older events for this subscription. */
  dropped: boolean;
}

export type WebUIEventCallback = (payload: WebUIJSONValue, meta: WebUIEventMeta) => void;

export interface WebUIEventHandle extends WebUIReleasable {
  readonly subscriptionId: string | null;
  readonly name: string;
}

/* WebUIExternalFileSource/Point/Item/RejectedItem, WebUIExternalFilesImportEvent
 * /Callback, and WebUIExternalFilesAPI live in nexus-resource-io.d.ts (imported
 * above): pickFiles/importDirectory return that item shape inside an operation
 * envelope. */

export interface WebUILifecycleHandle {
  release(): WebUIReleaseResult;
  unsubscribe(): WebUIReleaseResult;
}

export interface WebUIWindowCloseOptions extends WebUIRequestOptions {
  reason?: string;
}

export interface WebUIWindowCloseResult {
  closed: true;
}

export interface WebUIWindowAPI {
  close(options?: WebUIWindowCloseOptions): Promise<WebUIWindowCloseResult>;
}

export type WebUILifecycleKind =
  | 'ready'
  | 'stale'
  | 'disconnected'
  | 'reconnected'
  | 'session_closed';

export interface WebUIReadyInfo {
  protocolVersion: number;
  wireRevision: number;
  connectionEpoch: number;
  features: string[];
  [extra: string]: WebUIJSONValue | string[] | undefined;
}

/* --------------------------------------------------------------- resource */

/* The eight low-level resource.* operation types (WebUICancelledOutcome,
 * WebUISaveCommitItem, WebUIImportReceiptRecord, ...) live in
 * nexus-resource-io.d.ts, imported above. */

export interface WebUIResourceRef {
  resourceId: string;
  kind: string;
  mime: string;
  byteLength: number;
  revision: number;
  [extra: string]: WebUIJSONValue;
}

export interface WebUIResourceInfoResult {
  resourceRef: WebUIResourceRef;
}

export interface WebUIResourceUrlResult {
  resourceRef: WebUIResourceRef;
  url: string;
  expiresAtUnix: number;
}

export interface WebUIResourceUrlOptions extends WebUIRequestOptions {
  /** Native video playback with byte-range reads. Trusted virtual-local pages only. */
  mode?: 'default' | 'media';
}

export interface WebUIResourceUploadOptions extends WebUIRequestOptions {
  mime?: string;
}

export interface WebUIResourceUploadResult {
  uploadUrl: string;
  resourceId: string;
  expiresAtUnix: number;
  byteLength: number;
  mime: string;
}

export type WebUIResourceUploadBody = Blob | ArrayBuffer | ArrayBufferView;

export interface WebUIActionWithResourceInput {
  resource: WebUIResourceUploadBody;
  mime?: string;
  params?: Record<string, WebUIJSONValue>;
}

export interface NexusResourceMeta {
  resourceId: string;
  kind: string;
  mime: string;
  byteLength: number;
  revision: number;
  width?: number;
  height?: number;
  channels?: number;
  format?: string;
  colorSpace?: string;
  publishSource?: string;
  originalSourceError?: string;
  canvasExportable?: boolean | null;
  transport?: 'blob' | 'data_url';
  [extra: string]: WebUIJSONValue | undefined;
}

export interface NexusResourceImageResult {
  image: HTMLImageElement;
  ref: WebUIResourceRef;
  meta: NexusResourceMeta;
}

export interface NexusResourceImageBitmapResult {
  bitmap: ImageBitmap;
  ref: WebUIResourceRef;
  meta: NexusResourceMeta;
}

export interface NexusResourceHDRBytesResult {
  buffer: ArrayBuffer;
  ref: WebUIResourceRef;
  meta: NexusResourceMeta;
}

export interface NexusResourceKitMethods {
  loadImage(resourceRef: WebUIResourceRef, options?: WebUIRequestOptions): Promise<NexusResourceImageResult>;
  loadImageBitmap(
    resourceRef: WebUIResourceRef,
    options?: WebUIRequestOptions,
  ): Promise<NexusResourceImageBitmapResult>;
  loadHDRBytes(resourceRef: WebUIResourceRef, options?: WebUIRequestOptions): Promise<NexusResourceHDRBytesResult>;
}

export interface NexusResourceKitModule {
  readonly NEXUS_RESOURCE_KIT_VERSION: string;
  readonly version: string;
  /** `resourceIO` is present only when nexus-resource-io.js was also loaded before this file. */
  attach<TWebUI extends NexusWebUI>(webui: TWebUI): TWebUI & { resource: TWebUI['resource'] & NexusResourceKitMethods; resourceIO?: NexusResourceIO };
  createResourceKit(webui: NexusWebUI): NexusResourceKitMethods;
}

/* The resourceIO convenience layer's types (NexusImportEvent, NexusResourceIO,
 * the adapter protocol, ...) live in nexus-resource-io.d.ts, re-exported above. */

/* ------------------------------------------------------------------ store */

export interface WebUIStoreError {
  code: string;
  message: string;
}

interface WebUIStoreSnapshotBase {
  /** State key this store was created for. */
  key: string;
  /** True until the first real host snapshot (or error) arrives. */
  loading: boolean;
  error: WebUIStoreError | null;
  snapshotRevision: number;
}

export interface WebUIListStoreSnapshot<TItem = Record<string, WebUIJSONValue>>
  extends WebUIStoreSnapshotBase {
  items: TItem[];
  ids: string[];
  entities: Record<string, TItem>;
  truncated: boolean;
  nextCursor: string | null;
}

export interface WebUIItemStoreSnapshot<TItem = Record<string, WebUIJSONValue>>
  extends WebUIStoreSnapshotBase {
  item: TItem | null;
}

export type WebUIStoreSnapshot<TItem = Record<string, WebUIJSONValue>> =
  | WebUIListStoreSnapshot<TItem>
  | WebUIItemStoreSnapshot<TItem>;

export interface WebUIStoreOptions extends WebUIRequestOptions {
  /**
   * Snapshot shape of the underlying state: 'list' (default) yields
   * items/ids snapshots, 'item' yields a single-item snapshot.
   */
  shape?: 'list' | 'item';
}

export type WebUIStoreListener<TSnapshot> = (
  snapshot: TSnapshot,
  meta: { key: string; canonicalKey: string | null; subscriptionId: string | null },
) => void;

export type WebUIStoreMeta = { key: string; canonicalKey: string | null; subscriptionId: string | null };

export type WebUIStoreSelector<TSnapshot, TSelected> = (snapshot: TSnapshot) => TSelected;

export type WebUIStoreSelectorListener<TSelected> = (
  selected: TSelected,
  previous: TSelected | undefined,
  meta: WebUIStoreMeta,
) => void;

export type WebUIStoreEquality<TSelected> = (previous: TSelected, next: TSelected) => boolean;

/** Function returned by store.subscribe; call it to remove the listener. */
export interface WebUIStoreUnsubscriber {
  (): WebUIReleaseResult;
  unsubscribe(): WebUIReleaseResult;
  release(): WebUIReleaseResult;
}

export interface WebUIStateStore<TSnapshot extends WebUIStoreSnapshotBase = WebUIStoreSnapshot> {
  readonly key: string;
  readonly shape: 'list' | 'item';
  readonly disposed: boolean;
  /**
   * Current snapshot, synchronously. Reference-stable: equivalent content
   * keeps the exact same object, so shallow compares can bail out.
   */
  getSnapshot(): TSnapshot;
  /** Calls listener immediately with the current snapshot, then on changes. */
  subscribe(listener: WebUIStoreListener<TSnapshot>): WebUIStoreUnsubscriber;
  /** Calls listener immediately, then only when selected value or store meta changes. */
  select<TSelected>(
    selector: WebUIStoreSelector<TSnapshot, TSelected>,
    listener: WebUIStoreSelectorListener<TSelected>,
    equalityFn?: WebUIStoreEquality<TSelected>,
  ): WebUIStoreUnsubscriber;
  dispose(): void;
}

/* ---------------------------------------------------------- interaction */

/** 'rotation' writes the active rotationMode as 3 radians (Euler order, or XYZ for QUATERNION/AXIS_ANGLE); 'rotation_euler' writes rotation_euler directly. */
export type WebUITransformPropertyPath = 'location' | 'rotation' | 'rotation_euler' | 'scale';

export type WebUIVector3 = readonly [number, number, number];

export interface WebUITransformTarget {
  targetId: string;
  propertyPath: WebUITransformPropertyPath;
}

export interface WebUITransformUpdate extends WebUITransformTarget {
  value: WebUIVector3;
}

export interface WebUITransformBeginOptions extends WebUIRequestOptions {
  interactionId?: string;
  targets: readonly WebUITransformTarget[];
  requestOptions?: WebUIRequestOptions;
}

export interface WebUITransformCommitResult {
  interactionId: string;
  action: 'commit';
  targetCount: number;
  previewErrors: number;
  writeErrors: number;
  undoPushed: boolean;
  lastPreviewErrorCode?: string;
  lastWriteErrorCode?: string;
  undoErrorCode?: string;
  [extra: string]: WebUIJSONValue | undefined;
}

export interface WebUITransformCancelResult {
  interactionId: string;
  action: 'cancel';
  targetCount?: number;
  previewErrors?: number;
  writeErrors?: number;
  cancelled?: boolean;
  lastPreviewErrorCode?: string;
  lastWriteErrorCode?: string;
  [extra: string]: WebUIJSONValue | undefined;
}

export interface WebUITransformInteraction {
  readonly interactionId: string;
  readonly targets: readonly WebUITransformTarget[];
  readonly beginResult: Record<string, WebUIJSONValue> | null;
  readonly active: boolean;
  /** Accumulates changed target/property values; each send includes every pair updated in this operation. */
  update(updates: readonly WebUITransformUpdate[]): boolean;
  /** Requires all begin targets, using the accumulated preview when updates is omitted. */
  commit(
    updates?: readonly WebUITransformUpdate[],
    options?: WebUIRequestOptions,
  ): Promise<WebUITransformCommitResult>;
  cancel(options?: WebUIRequestOptions): Promise<WebUITransformCancelResult>;
  dispose(): void;
  isSuppressed(targetId: string, propertyPath: WebUITransformPropertyPath): boolean;
}

export interface WebUITransformDragContext {
  phase: 'start' | 'move' | 'end';
  interactionId: string;
  targets: readonly WebUITransformTarget[];
  startEvent: PointerEvent;
}

export interface WebUITransformPreviewMeta {
  phase: 'start' | 'move' | 'end';
  interactionId: string;
  coalescedEvents: readonly PointerEvent[];
}

export interface WebUITransformDragOptions {
  interactionId?: string;
  element?: EventTarget & {
    addEventListener(type: string, listener: EventListenerOrEventListenerObject, options?: boolean | AddEventListenerOptions): void;
    removeEventListener(type: string, listener: EventListenerOrEventListenerObject, options?: boolean | EventListenerOptions): void;
    setPointerCapture?(pointerId: number): void;
    releasePointerCapture?(pointerId: number): void;
  };
  targets: readonly WebUITransformTarget[];
  requestOptions?: WebUIRequestOptions;
  beginOptions?: WebUIRequestOptions;
  commitOptions?: WebUIRequestOptions;
  cancelOptions?: WebUIRequestOptions;
  updates(event: PointerEvent, context: WebUITransformDragContext): readonly WebUITransformUpdate[] | WebUIVector3;
  onPreview?(updates: readonly WebUITransformUpdate[], meta: WebUITransformPreviewMeta): void;
  onCommit?(result: WebUITransformCommitResult, meta: { interactionId: string }): void;
  onCancel?(result: WebUITransformCancelResult, meta: { phase: string; interactionId: string }): void;
  onError?(error: WebUIError, meta: { phase: string; interactionId: string }): void;
}

export interface WebUITransformDragGesture {
  readonly interactionId: string;
  readonly active: boolean;
  readonly ready: Promise<WebUITransformInteraction>;
  cancel(): void;
}

export interface WebUITransformAPI {
  begin(options: WebUITransformBeginOptions): Promise<WebUITransformInteraction>;
  drag(pointerEvent: PointerEvent, options: WebUITransformDragOptions): WebUITransformDragGesture;
  isSuppressed(targetId: string, propertyPath: WebUITransformPropertyPath): boolean;
}

/* -------------------------------------------------------------- main API */

export interface NexusWebUI {
  /** Host-confirmed handshake; resolves with the negotiated feature set. */
  ready(): Promise<WebUIReadyInfo>;
  dispose(): void;
  action: {
    call(
      name: string,
      payload?: WebUIJSONValue,
      options?: WebUIRequestOptions,
    ): Promise<WebUIJSONValue>;
    callWithResource(
      name: string,
      input: WebUIActionWithResourceInput,
      options?: WebUIRequestOptions,
    ): Promise<WebUIJSONValue>;
  };
  state: {
    get(
      key: string,
      query?: WebUIStateQuery | null,
      options?: WebUIRequestOptions,
    ): Promise<WebUIStateGetResult>;
    subscribe<TSnapshot = WebUISnapshot>(
      key: string,
      query: WebUIStateQuery | null | undefined,
      handler: WebUIStateCallback<TSnapshot>,
      options?: WebUIRequestOptions,
    ): Promise<WebUISubscriptionHandle<TSnapshot>>;
    unsubscribe(
      target: WebUISubscriptionHandle | string,
      options?: WebUIRequestOptions,
    ): Promise<{ unsubscribed: boolean }>;
    describe(
      key?: string | null,
      options?: WebUIRequestOptions,
    ): Promise<Record<string, WebUIJSONValue>>;
    store<TItem = Record<string, WebUIJSONValue>>(
      key: string,
      query?: WebUIStateQuery | null,
      options?: WebUIStoreOptions & { shape?: 'list' },
    ): WebUIStateStore<WebUIListStoreSnapshot<TItem>>;
    store<TItem = Record<string, WebUIJSONValue>>(
      key: string,
      query: WebUIStateQuery | null | undefined,
      options: WebUIStoreOptions & { shape: 'item' },
    ): WebUIStateStore<WebUIItemStoreSnapshot<TItem>>;
  };
  lifecycle: {
    on(kind: WebUILifecycleKind, handler: (payload: Record<string, WebUIJSONValue>) => void): WebUILifecycleHandle;
  };
  event: {
    on(name: string, handler: WebUIEventCallback, options?: WebUIRequestOptions): Promise<WebUIEventHandle>;
  };
  externalFiles: WebUIExternalFilesAPI;
  window: WebUIWindowAPI;
  resource: {
    info(resourceId: string, options?: WebUIRequestOptions): Promise<WebUIResourceInfoResult>;
    upload(resource: WebUIResourceUploadBody, options?: WebUIResourceUploadOptions): Promise<WebUIResourceUploadResult>;
    url(resourceRef: WebUIResourceRef, options?: WebUIResourceUrlOptions): Promise<WebUIResourceUrlResult>;
    arrayBuffer(resourceRef: WebUIResourceRef, options?: WebUIRequestOptions): Promise<ArrayBuffer>;
    // The first six low-level Resource IO operations resolve an operation
    // envelope. Its result uses the shared item/outcome shapes declared in
    // nexus-resource-io.d.ts; save operations never return a real path.
    // timeoutMs covers the start response only. The completion event, native
    // dialog and save work have no operation timeout. A timeout leaves the
    // outcome unknown, including whether a save already wrote files.
    pickFiles(options?: WebUIPickFilesOptions): Promise<WebUIResourceOperationEnvelope<WebUICancelledOutcome | WebUIExternalFilesImportEvent>>;
    importDirectory(options?: { initialPath?: string } & WebUIRequestOptions): Promise<WebUIResourceOperationEnvelope<WebUICancelledOutcome | WebUIExternalFilesImportEvent>>;
    pickSaveTarget(options?: WebUISaveTargetOptions): Promise<WebUIResourceOperationEnvelope<WebUICancelledOutcome | { destinationRef: WebUIDestinationRef }>>;
    pickSaveDirectory(options?: { initialPath?: string } & WebUIRequestOptions): Promise<WebUIResourceOperationEnvelope<WebUICancelledOutcome | { destinationRef: WebUIDestinationRef }>>;
    commitSaveResource(item: WebUISaveCommitItem, options?: WebUIRequestOptions): Promise<WebUIResourceOperationEnvelope<WebUISaveCommitOutcome>>;
    commitSaveResources(request: { items: readonly WebUISaveCommitItem[] }, options?: WebUIRequestOptions): Promise<WebUIResourceOperationEnvelope<WebUISaveCommitOutcome[]>>;
    /** A successful response resolves {cancelled: true} and rejects the still-pending operation with code 'cancelled'. */
    cancelOperation(operationId: string, options?: WebUIRequestOptions): Promise<{ cancelled: boolean }>;
    reportImport(records: readonly WebUIImportReceiptRecord[], options?: WebUIRequestOptions): Promise<{ recorded: boolean }>;
  } & Partial<NexusResourceKitMethods>;
  interaction: {
    transform: WebUITransformAPI;
    schedule?(): void;
    dispose?(): void;
  };
}

declare global {
  interface Window {
    acquireNexusWebUI(): NexusWebUI;
    whenNexusWebUIReady(): Promise<WebUIReadyInfo>;
  }
}

/* --------------------------------------------------- framework adapters */

/** React 18+ subset consumed by the React adapter. */
export interface ReactLikeForWebUI {
  useSyncExternalStore<T>(subscribe: (onStoreChange: () => void) => () => void, getSnapshot: () => T): T;
  useRef<T>(initial: T | null): { current: T | null };
  useCallback<T extends (...args: never[]) => unknown>(callback: T, deps: readonly unknown[]): T;
}

export interface NexusWebUIReactHooks {
  useWebUIState<TItem = Record<string, WebUIJSONValue>>(
    key: string,
    query?: WebUIStateQuery | null,
    options?: WebUIStoreOptions & { shape?: 'list' },
  ): WebUIListStoreSnapshot<TItem>;
  useWebUIState<TItem = Record<string, WebUIJSONValue>>(
    key: string,
    query: WebUIStateQuery | null | undefined,
    options: WebUIStoreOptions & { shape: 'item' },
  ): WebUIItemStoreSnapshot<TItem>;
}

export interface NexusWebUIReactModule {
  createWebUIHooks(react: ReactLikeForWebUI, webui?: NexusWebUI): NexusWebUIReactHooks;
}

/** Vue 3 subset consumed by the Vue adapter. */
export interface VueLikeForWebUI {
  shallowRef<T>(value: T): { value: T };
  getCurrentScope?(): unknown;
  onScopeDispose?(fn: () => void): void;
}

export interface NexusWebUIVueState<TSnapshot extends WebUIStoreSnapshotBase = WebUIStoreSnapshot> {
  snapshot: { value: TSnapshot };
  store: WebUIStateStore<TSnapshot>;
  dispose(): void;
}

export interface NexusWebUIVueComposables {
  useWebUIState<TItem = Record<string, WebUIJSONValue>>(
    key: string,
    query?: WebUIStateQuery | null,
    options?: WebUIStoreOptions & { shape?: 'list' },
  ): NexusWebUIVueState<WebUIListStoreSnapshot<TItem>>;
  useWebUIState<TItem = Record<string, WebUIJSONValue>>(
    key: string,
    query: WebUIStateQuery | null | undefined,
    options: WebUIStoreOptions & { shape: 'item' },
  ): NexusWebUIVueState<WebUIItemStoreSnapshot<TItem>>;
}

export interface NexusWebUIVueModule {
  createWebUIComposables(vue: VueLikeForWebUI, webui?: NexusWebUI): NexusWebUIVueComposables;
}

/** Svelte-store-contract wrapper returned by the Svelte adapter. */
export interface NexusWebUISvelteStore<TSnapshot extends WebUIStoreSnapshotBase = WebUIStoreSnapshot> {
  subscribe(run: (snapshot: TSnapshot) => void): () => void;
  getSnapshot(): TSnapshot;
  dispose(): void;
}

export interface NexusWebUISvelteStores {
  stateStore<TItem = Record<string, WebUIJSONValue>>(
    key: string,
    query?: WebUIStateQuery | null,
    options?: WebUIStoreOptions & { shape?: 'list' },
  ): NexusWebUISvelteStore<WebUIListStoreSnapshot<TItem>>;
  stateStore<TItem = Record<string, WebUIJSONValue>>(
    key: string,
    query: WebUIStateQuery | null | undefined,
    options: WebUIStoreOptions & { shape: 'item' },
  ): NexusWebUISvelteStore<WebUIItemStoreSnapshot<TItem>>;
}

export interface NexusWebUISvelteModule {
  createWebUIStores(webui?: NexusWebUI): NexusWebUISvelteStores;
}

declare global {
  // Each global below is defined only when its matching sibling <script> was loaded.
  const NEXUS_RESOURCE_KIT_VERSION: string;
  const NexusWebUIReact: NexusWebUIReactModule;
  const NexusWebUIVue: NexusWebUIVueModule;
  const NexusWebUISvelte: NexusWebUISvelteModule;
  const NexusResourceKit: NexusResourceKitModule;
}
