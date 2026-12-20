/*
 * TypeScript declarations for the Resource IO web SDK layer.
 *
 * Split out of nexus-webui.d.ts purely to keep that file under the
 * maintainability file-length budget -- mirrors how
 * runtime/webui/resource/io_protocol.py was split out of protocol.py on the
 * Python side for the same reason. This file describes:
 * - The eight low-level resource.* operation types (pickFiles,
 *   importDirectory, pickSaveTarget, pickSaveDirectory, commitSaveResource,
 *   commitSaveResources, cancelOperation, reportImport) referenced by
 *   NexusWebUI['resource'] in nexus-webui.d.ts.
 * - The resourceIO convenience layer (nexus-resource-io.js /
 *   nexus-resource-dom.js): NexusImportEvent, NexusResourceIO, the adapter
 *   protocol, and the two module factories.
 * - The shared enable/disable contract exposed by the standard file-input and
 *   download takeover scripts.
 *
 * nexus-webui.d.ts re-exports everything here (`export * from
 * './nexus-resource-io'`), so consumers can keep importing resourceIO types
 * from either file; copy both files next to your page sources together.
 */

import type {
  NexusResourceMeta,
  WebUIActionWithResourceInput,
  WebUIEventHandle,
  WebUIEventMeta,
  WebUIJSONValue,
  WebUIRequestOptions,
  WebUIResourceRef,
  WebUIResourceUploadBody,
  NexusWebUI,
} from './nexus-webui';

/* ------------------------------------------------------------ external files */

/**
 * externalFiles.onImport emits 'drop' plus either the legacy 'paste' source or
 * Resource IO's precise 'paste_files' / 'paste_image' sources. 'pick_files' /
 * 'import_directory' come from the matching resource.* operations below.
 */
export type WebUIExternalFileSource =
  | 'drop'
  | 'paste'
  | 'paste_files'
  | 'paste_image'
  | 'pick_files'
  | 'import_directory';

export interface WebUIExternalFilePoint {
  x: number;
  y: number;
}

export interface WebUIExternalFileItem {
  itemId: string;
  name: string;
  mime: string;
  byteLength: number;
  width?: number | null;
  height?: number | null;
  resourceRef: WebUIResourceRef;
}

export interface WebUIExternalFileRejectedItem {
  name: string;
  code: string;
  message: string;
}

export interface WebUIExternalFilesImportEvent {
  importId: string;
  source: WebUIExternalFileSource;
  clientPoint: WebUIExternalFilePoint | null;
  files: WebUIExternalFileItem[];
  rejected: WebUIExternalFileRejectedItem[];
}

export type WebUIExternalFilesImportCallback = (
  event: WebUIExternalFilesImportEvent,
  meta: WebUIEventMeta,
) => void;

export interface WebUIExternalFilesAPI {
  onImport(handler: WebUIExternalFilesImportCallback, options?: WebUIRequestOptions): Promise<WebUIEventHandle>;
}

/** Public enable/disable control exposed by each standard Web takeover script. */
export interface NexusTakeoverModule {
  readonly version: string;
  enable(): void;
  disable(): void;
}

/* ------------------------------------------------- low-level resource IO */

/** Completion envelope returned by the six asynchronous pick/save operations. */
export interface WebUIResourceOperationEnvelope<TResult> {
  operationId: string;
  result: TResult;
}

/**
 * Every pick/save-target operation's envelope contains this result when the
 * user dismisses the native dialog -- cancel is a normal outcome, not an
 * error. commitSaveResource(s) never produces this result.
 */
export interface WebUICancelledOutcome {
  cancelled: true;
}

export interface WebUIResourceIORequestOptions extends WebUIRequestOptions {
  /** Native file dialog filter, e.g. "*.png;*.jpg". Display-only: never a security boundary. */
  filterGlob?: string;
  initialPath?: string;
}

export interface WebUIPickFilesOptions extends WebUIResourceIORequestOptions {
  /** True (default) opens the multi-file dialog; false opens a single-file dialog. */
  multiple?: boolean;
}

export interface WebUISaveTargetOptions extends WebUIResourceIORequestOptions {
  suggestedName?: string;
}

export interface WebUIDestinationRef {
  destinationId: string;
  kind: 'file' | 'directory';
  /** Selected basename when the file existed at picker completion and the window allows confirming replacement. */
  existingFileName?: string;
}

/**
 * "confirm" and "error" currently behave identically (both fail with code
 * "name_conflict" on a clash) at commit time, independently of the file picker.
 * Retry with "overwrite" or "rename" to proceed past a conflict.
 */
export type WebUISaveConflictPolicy = 'confirm' | 'overwrite' | 'rename' | 'error';

export interface WebUISaveCommitItem {
  destinationId: string;
  resourceId: string;
  suggestedName?: string;
  onConflict?: WebUISaveConflictPolicy;
}

export interface WebUISaveCommitOutcome {
  ok: boolean;
  code: string | null;
  fileName: string | null;
  byteLength: number | null;
  message: string;
}

export type WebUIImportReceiptKind = 'resource_loaded' | 'failed' | 'released';

export interface WebUIImportReceiptRecord {
  importId: string;
  traceId: string;
  receipt: WebUIImportReceiptKind;
  itemIds: readonly string[];
  ok: boolean;
  message?: string | null;
  error?: string | null;
}

/* --------------------------------------------------------- resource IO kit */

export interface NexusImportPoint {
  x: number;
  y: number;
}

/** Why `placement.fallbackPoint` differs from `placement.clientPoint`; null means it did not. */
export type NexusPlacementFallbackReason = 'missing' | 'invalid' | 'out_of_bounds' | null;

export interface NexusImportPlacement {
  coordinateSpace: 'css';
  clientPoint: NexusImportPoint | null;
  viewportCenter: NexusImportPoint;
  /** Always usable: clientPoint when valid and in-bounds, otherwise viewportCenter. */
  fallbackPoint: NexusImportPoint;
  fallbackReason: NexusPlacementFallbackReason;
}

export interface NexusImportedImage {
  item: WebUIExternalFileItem;
  image: HTMLImageElement;
  ref: WebUIResourceRef;
  meta: NexusResourceMeta;
}

export interface NexusImportedText {
  item: WebUIExternalFileItem;
  text: string;
  ref: WebUIResourceRef;
}

/**
 * Metadata only -- bytes are not eagerly fetched or acknowledged as loaded.
 * Call webui.resource.arrayBuffer(ref) during the 600-second import lease and
 * retain the returned ArrayBuffer for longer use; report `released` for early cleanup.
 */
export interface NexusImportedBinary {
  item: WebUIExternalFileItem;
  ref: WebUIResourceRef;
}

export interface NexusImportEvent {
  importId: string | null;
  /** Derived by the kit (defaults to importId); the host never sends one. */
  traceId: string;
  source: WebUIExternalFileSource;
  /** Shorthand for placement.fallbackPoint. */
  point: NexusImportPoint;
  placement: NexusImportPlacement;
  /** Raw wire items, unclassified. */
  files: WebUIExternalFileItem[];
  /** Successfully decoded images in their relative order from files. */
  images: NexusImportedImage[];
  /** Successfully decoded text in its relative order from files. */
  texts: NexusImportedText[];
  binaries: NexusImportedBinary[];
  rejected: WebUIExternalFileRejectedItem[];
  /** Nearest ancestor with [data-nexus-import] (or a bare <canvas>) at `point`; computed by the kit, never sent by the host. */
  targetElement: Element | null;
  /** The untouched (already-sanitized) wire payload this event was built from. */
  raw: WebUIJSONValue;
}

/** A completed file or directory pick has no import event subscription. */
export type NexusImportEventMeta = WebUIEventMeta | {
  name: 'nexus.external_files.import';
  subscriptionId: null;
  dropped: false;
};

export type NexusImportEventCallback = (event: NexusImportEvent, meta: NexusImportEventMeta) => void;

export interface NexusResourceIOSubscriptionHandle {
  release(): Promise<{ unsubscribed: boolean }>;
  unsubscribe(): Promise<{ unsubscribed: boolean }>;
}

/** The request budget covers the start response. A native dialog can stay open longer. */
export interface NexusPickOptions extends WebUIRequestOptions {
  /** Extensions ("['.png']"), mime types ("image/png"), or "image/*"; narrows the native dialog filter only. */
  accept?: string | readonly string[];
  initialPath?: string;
}

export interface NexusPickFilesOptions extends NexusPickOptions {
  /** True (default) allows selecting multiple files; false opens a single-file dialog. */
  multiple?: boolean;
}

/**
 * timeoutMs applies separately to target selection, each upload-ticket
 * request and the commit start response. The dialog, upload body and
 * disk writes follow their own lifecycles. A timeout leaves the save
 * outcome unknown, including whether any files were written.
 */
export interface NexusSaveOptions extends WebUIRequestOptions {
  name?: string;
  mime?: string;
  accept?: string | readonly string[];
  initialPath?: string;
  onConflict?: WebUISaveConflictPolicy;
}

export interface NexusSaveFilesItem {
  bytes: WebUIResourceUploadBody;
  mime?: string;
  name?: string;
  onConflict?: WebUISaveConflictPolicy;
}

export interface NexusSaveResult {
  ok: boolean;
  /** True when the user dismissed the save-target dialog; the other fields are then all null/default. */
  cancelled: boolean;
  fileName: string | null;
  byteLength: number | null;
  code: string | null;
  message: string;
}

export interface NexusResourceAdapterContext {
  element: Element;
  importEvent: NexusImportEvent;
  point: NexusImportPoint;
  placement: NexusImportPlacement;
  webui: NexusWebUI;
  /** Converts a page CSS point (defaults to placement.fallbackPoint) into target-element-local coordinates. */
  localPoint(target?: Element): NexusImportPoint;
}

export interface NexusResourceAdapterExportContext {
  element: Element;
  webui: NexusWebUI;
}

/** Third-party/complex-component adapter protocol; see nexus-resource-adapter-*.js for an example. */
export interface NexusResourceAdapter {
  id: string;
  /** Higher runs first. Built-ins: canvas=10, DOM default=0. User adapters default to 50. */
  priority?: number;
  canHandle(ctx: NexusResourceAdapterContext): boolean;
  import(ctx: NexusResourceAdapterContext): void | Promise<void>;
  export?(ctx: NexusResourceAdapterExportContext): Promise<{ blob: Blob; mime: string; suggestedName?: string }>;
  dispose?(): void;
}

export interface NexusResourceAdapterHandle {
  unregister(): void;
}

export interface NexusFabricObjectLike {
  set(options: Record<string, string | number>): void;
}

export interface NexusFabricPromiseImageFactoryLike {
  fromURL(url: string): Promise<NexusFabricObjectLike | null | undefined>;
}

export interface NexusFabricCallbackImageFactoryLike {
  fromURL(
    url: string,
    callback: (image: NexusFabricObjectLike | null | undefined) => void,
  ): void;
}

export interface NexusFabricCanvasLike {
  lowerCanvasEl?: HTMLCanvasElement;
  upperCanvasEl?: HTMLCanvasElement;
  wrapperEl?: Element;
  getZoom?(): number;
  add(object: object): void;
  requestRenderAll?(): void;
  getElement?(): HTMLCanvasElement;
}

export interface NexusFabricNamespaceLike {
  Image?: NexusFabricCallbackImageFactoryLike | NexusFabricPromiseImageFactoryLike;
  FabricImage?: NexusFabricPromiseImageFactoryLike;
  Textbox?: new (text: string, options: Record<string, string | number>) => object;
}

export interface NexusResourceAdapterFabricOptions {
  canvas: NexusFabricCanvasLike;
  fabric?: NexusFabricNamespaceLike;
  id?: string;
  priority?: number;
}

export interface NexusResourceAdapterFabricModule {
  readonly NEXUS_RESOURCE_ADAPTER_FABRIC_VERSION: string;
  readonly version: string;
  readonly ADAPTED_LIBRARY: 'fabric';
  readonly ADAPTED_LIBRARY_VERSION_RANGE: string;
  create(options: NexusResourceAdapterFabricOptions): NexusResourceAdapter;
}

export interface NexusEnableDOMOptions {
  /** Rebinds click delegation to this root instead of `document`. */
  root?: Document | Element;
  /** false tears down click delegation without rebinding (opt out of zero-code entirely). */
  enabled?: boolean;
}

export interface NexusResourceIO {
  onImport(handler: NexusImportEventCallback): Promise<NexusResourceIOSubscriptionHandle>;
  /** Fires only when the delivered event has at least one file. */
  onFiles(handler: NexusImportEventCallback): Promise<NexusResourceIOSubscriptionHandle>;
  /** Fires only when the delivered event has at least one image. */
  onImages(handler: NexusImportEventCallback): Promise<NexusResourceIOSubscriptionHandle>;
  /** Fires only when the delivered event has at least one text item. */
  onText(handler: NexusImportEventCallback): Promise<NexusResourceIOSubscriptionHandle>;
  /** Resolves null (not an error) when the user cancels the native dialog. */
  pickFiles(options?: NexusPickFilesOptions): Promise<NexusImportEvent | null>;
  pickImages(options?: NexusPickFilesOptions): Promise<NexusImportEvent | null>;
  importDirectory(options?: NexusPickOptions): Promise<NexusImportEvent | null>;
  pickSaveDirectory(options?: NexusPickOptions): Promise<WebUICancelledOutcome | { destinationRef: WebUIDestinationRef }>;
  saveFile(bytes: WebUIResourceUploadBody, options?: NexusSaveOptions): Promise<NexusSaveResult>;
  saveFiles(items: readonly NexusSaveFilesItem[], options?: NexusSaveOptions): Promise<NexusSaveResult[]>;
  saveText(text: string, options?: NexusSaveOptions): Promise<NexusSaveResult>;
  saveJSON(value: WebUIJSONValue, options?: NexusSaveOptions): Promise<NexusSaveResult>;
  saveCanvas(canvas: HTMLCanvasElement, options?: NexusSaveOptions): Promise<NexusSaveResult>;
  callActionWithResource(
    actionName: string,
    options: WebUIActionWithResourceInput & { requestOptions?: WebUIRequestOptions },
  ): Promise<WebUIJSONValue>;
  /** Rejects with 'unsupported_feature' without the DOM module, or 'cancelled' on a closed DOM instance. */
  registerAdapter(adapter: NexusResourceAdapter): Promise<NexusResourceAdapterHandle>;
  /** Rejects with code 'unsupported_feature' unless nexus-resource-dom.js was also loaded. */
  enableDOM(options?: NexusEnableDOMOptions): Promise<boolean>;
  dispose(): void;
}

export interface NexusResourceIOModule {
  readonly NEXUS_RESOURCE_IO_VERSION: string;
  readonly version: string;
  createResourceIO(webui: NexusWebUI): NexusResourceIO;
}

export interface NexusResourceDOMExtension {
  dispatch(ctx: { element: Element; event: NexusImportEvent; webui: NexusWebUI }): Promise<void>;
  disposeDom(): void;
  registerAdapter(adapter: NexusResourceAdapter): Promise<NexusResourceAdapterHandle>;
  enableDOM(options?: NexusEnableDOMOptions): Promise<boolean>;
}

export interface NexusResourceDOMModule {
  readonly NEXUS_RESOURCE_DOM_VERSION: string;
  readonly version: string;
  installInto(resourceIO: NexusResourceIO, ctx: Record<string, unknown>): NexusResourceDOMExtension;
}

declare global {
  // Each global below is defined only when its matching sibling <script> was loaded.
  const NEXUS_RESOURCE_IO_VERSION: string;
  const NEXUS_RESOURCE_DOM_VERSION: string;
  const NexusResourceIO: NexusResourceIOModule;
  const NexusResourceDOM: NexusResourceDOMModule;
  const NexusResourceAdapterFabric: NexusResourceAdapterFabricModule;
  const NEXUS_FILE_INPUT_TAKEOVER_VERSION: string;
  const NexusFileInputTakeover: NexusTakeoverModule;
  const NEXUS_DOWNLOAD_TAKEOVER_VERSION: string;
  const NexusDownloadTakeover: NexusTakeoverModule;
}
