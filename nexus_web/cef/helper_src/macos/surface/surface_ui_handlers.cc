#include "surface/surface_ui_handlers.h"
#include <utility>

SurfaceLifeSpanHandler::SurfaceLifeSpanHandler(
    CefRefPtr<SurfaceClientContext> context,
    std::shared_ptr<nexus_web_helper::PopupBrowserOwner> popups)
    : context_(context), popups_(std::move(popups)) {
}

bool SurfaceLifeSpanHandler::OnBeforePopup(
    CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame>, int popup_id,
    const CefString&, const CefString&, WindowOpenDisposition, bool,
    const CefPopupFeatures&, CefWindowInfo&, CefRefPtr<CefClient>& client,
    CefBrowserSettings&, CefRefPtr<CefDictionaryValue>& extra_info, bool*) {
  return nexus_web_helper::PreparePopupBrowser(
      popups_, browser->GetIdentifier(), popup_id, client, extra_info);
}

void SurfaceLifeSpanHandler::OnBeforePopupAborted(
    CefRefPtr<CefBrowser> browser, int popup_id) {
  popups_->Retire({browser->GetIdentifier(), popup_id});
}

void SurfaceLifeSpanHandler::OnAfterCreated(CefRefPtr<CefBrowser> browser) {
  if (context_) {
    context_->OnAfterCreated(browser);
  }
}

bool SurfaceLifeSpanHandler::DoClose(CefRefPtr<CefBrowser> browser) {
  if (!context_) {
    return false;
  }
  return context_->DoClose(browser);
}

void SurfaceLifeSpanHandler::OnBeforeClose(CefRefPtr<CefBrowser> browser) {
  popups_->CloseAll();
  if (context_) {
    context_->OnBeforeClose(browser);
  }
}

SurfaceLoadHandler::SurfaceLoadHandler(
    CefRefPtr<SurfaceClientContext> context)
    : context_(context) {
}

void SurfaceLoadHandler::OnLoadEnd(CefRefPtr<CefBrowser> browser,
                                   CefRefPtr<CefFrame> frame,
                                   int http_status_code) {
  if (context_) {
    context_->OnLoadEnd(browser, frame, http_status_code);
  }
}

void SurfaceLoadHandler::OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                                              bool isLoading,
                                              bool canGoBack,
                                              bool canGoForward) {
  if (context_) {
    context_->OnLoadingStateChange(browser, isLoading, canGoBack,
                                   canGoForward);
  }
}

void SurfaceLoadHandler::OnLoadError(CefRefPtr<CefBrowser> browser,
                                     CefRefPtr<CefFrame> frame,
                                     ErrorCode error_code,
                                     const CefString& error_text,
                                     const CefString& failed_url) {
  if (context_) {
    context_->OnLoadError(browser, frame, error_code, error_text, failed_url);
  }
}

SurfaceDisplayHandler::SurfaceDisplayHandler(
    CefRefPtr<SurfaceClientContext> context)
    : context_(context) {
}

void SurfaceDisplayHandler::OnAddressChange(CefRefPtr<CefBrowser> browser,
                                            CefRefPtr<CefFrame> frame,
                                            const CefString& url) {
  if (context_) {
    context_->OnAddressChange(browser, frame, url);
  }
}

void SurfaceDisplayHandler::OnTitleChange(CefRefPtr<CefBrowser> browser,
                                          const CefString& title) {
  if (context_) {
    context_->OnTitleChange(browser, title);
  }
}

bool SurfaceDisplayHandler::OnCursorChange(
    CefRefPtr<CefBrowser> browser,
    CefCursorHandle cursor,
    cef_cursor_type_t type,
    const CefCursorInfo& custom_cursor_info) {
  if (!context_) {
    return false;
  }
  return context_->OnCursorChange(browser, cursor, type, custom_cursor_info);
}

SurfaceRequestHandler::SurfaceRequestHandler(
    CefRefPtr<SurfaceResourceRequestHandler> resource_request_handler,
    CefRefPtr<SurfaceClientContext> context)
    : resource_request_handler_(resource_request_handler), context_(context) {
}

CefRefPtr<CefResourceRequestHandler>
SurfaceRequestHandler::GetResourceRequestHandler(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    bool is_navigation,
    bool is_download,
    const CefString& request_initiator,
    bool& disable_default_handling) {
  if (!resource_request_handler_) {
    disable_default_handling = false;
    return nullptr;
  }
  if (!resource_request_handler_->ShouldHandleRequest(
          browser, frame, request, is_navigation, is_download,
          request_initiator, disable_default_handling)) {
    return nullptr;
  }
  return resource_request_handler_;
}

SurfaceRenderHandler::SurfaceRenderHandler(
    CefRefPtr<SurfaceClientContext> context)
    : context_(context) {
}

void SurfaceRenderHandler::GetViewRect(CefRefPtr<CefBrowser> browser,
                                       CefRect& rect) {
  if (context_) {
    context_->GetViewRect(browser, rect);
  }
}

bool SurfaceRenderHandler::GetRootScreenRect(CefRefPtr<CefBrowser> browser,
                                             CefRect& rect) {
  if (!context_) {
    return false;
  }
  return context_->GetRootScreenRect(browser, rect);
}

bool SurfaceRenderHandler::GetScreenPoint(CefRefPtr<CefBrowser> browser,
                                          int viewX,
                                          int viewY,
                                          int& screenX,
                                          int& screenY) {
  if (!context_) {
    return false;
  }
  return context_->GetScreenPoint(browser, viewX, viewY, screenX, screenY);
}

bool SurfaceRenderHandler::GetScreenInfo(CefRefPtr<CefBrowser> browser,
                                         CefScreenInfo& screen_info) {
  if (!context_) {
    return false;
  }
  return context_->GetScreenInfo(browser, screen_info);
}

void SurfaceRenderHandler::OnPopupShow(CefRefPtr<CefBrowser> browser,
                                       bool show) {
  if (context_) {
    context_->OnPopupShow(browser, show);
  }
}

void SurfaceRenderHandler::OnPopupSize(CefRefPtr<CefBrowser> browser,
                                       const CefRect& rect) {
  if (context_) {
    context_->OnPopupSize(browser, rect);
  }
}

void SurfaceRenderHandler::OnPaint(CefRefPtr<CefBrowser> browser,
                                   PaintElementType type,
                                   const RectList& dirty_rects,
                                   const void* buffer,
                                   int width,
                                   int height) {
  if (context_) {
    context_->OnPaint(browser, type, dirty_rects, buffer, width, height);
  }
}

void SurfaceRenderHandler::OnAcceleratedPaint(
    CefRefPtr<CefBrowser> browser,
    PaintElementType type,
    const RectList& dirty_rects,
    const CefAcceleratedPaintInfo& info) {
  if (context_) {
    context_->OnAcceleratedPaint(browser, type, dirty_rects, info);
  }
}

void SurfaceRenderHandler::OnImeCompositionRangeChanged(
    CefRefPtr<CefBrowser> browser,
    const CefRange& selected_range,
    const RectList& character_bounds) {
  if (context_) {
    context_->OnImeCompositionRangeChanged(browser, selected_range,
                                           character_bounds);
  }
}

void SurfaceLoadHandler::OnLoadStart(CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame, TransitionType transition_type) {
  // Only a committed navigation replaces the document. Cancellation before
  // commit must preserve the current context and its completed initialization.
  if (context_ && frame && frame->IsMain())
    context_->OnPageNavigation(browser);
}

void SurfaceRequestHandler::OnRenderProcessTerminated(CefRefPtr<CefBrowser> browser,
    TerminationStatus status, int error_code, const CefString& error_string) {
  if (context_) context_->OnPageRendererTerminated(browser);
}
