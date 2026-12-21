import AppKit
import Foundation
import WebKit

protocol BridgeDelegate: AnyObject {
    var trustedOrigin: (scheme: String, host: String, port: Int)? { get }
    func bridgeDidUpdatePlayback(active: Bool, playing: Bool, title: String, subtitle: String)
    func bridgeRequestedToggleFullscreen()
    func bridgeRequestedSwitchServer()
    func bridgeDidFinishShutdown()
    func bridgeDidBecomeReady()
}

final class SpectreBridge: NSObject, WKScriptMessageHandler {
    static let handlerName = "spectreMac"
    weak var delegate: BridgeDelegate?

    // Foundation and WebKit can disagree about the brackets around IPv6 literals.
    static func normalizedHost(_ host: String) -> String {
        host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
    }

    static func userScript(insetTop: Int, insetLeft: Int, fullscreen: Bool) -> WKUserScript {
        let js = """
        (function () {
          if (window !== window.top) return;
          var handlers = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.\(handlerName);
          if (!handlers) return;
          function post(payload) {
            try { handlers.postMessage(payload); } catch (_) {}
          }
          function applyInsets(top, left, fs) {
            try {
              var root = document.documentElement;
              if (!root || !root.style) return;
              root.classList.add('mac-app');
              root.classList.toggle('mac-fullscreen', !!fs);
              root.style.setProperty('--mac-inset-top', (top || 0) + 'px');
              root.style.setProperty('--mac-inset-left', (left || 0) + 'px');
            } catch (_) {}
          }
          window.spectreMac = {
            isApp: true,
            displayAsleep: false,
            insetTop: \(insetTop),
            insetLeft: \(insetLeft),
            fullscreen: \(fullscreen ? "true" : "false"),
            setPlayback: function (state) {
              if (!state || typeof state !== 'object') return;
              post({
                type: 'playback',
                active: !!state.active,
                playing: !!state.playing,
                title: String(state.title || ''),
                subtitle: String(state.subtitle || '')
              });
            },
            toggleFullscreen: function () {
              post({ type: 'toggleFullscreen' });
            },
            switchServer: function () {
              post({ type: 'switchServer' });
            },
            openExternal: function (url) {
              if (typeof url === 'string' && /^https?:\\/\\//i.test(url)) {
                post({ type: 'openExternal', url: url });
              }
            },
            notifyShutdownDone: function () {
              post({ type: 'shutdownDone' });
            },
            notifyReady: function () {
              post({ type: 'ready' });
            },
            _setDisplayAsleep: function (asleep) {
              if (this.displayAsleep === !!asleep) return;
              this.displayAsleep = !!asleep;
              window.dispatchEvent(new CustomEvent('spectremac:sleep', { detail: { asleep: !!asleep } }));
            },
            _applyState: function (top, left, fs) {
              var changed = this.fullscreen !== !!fs;
              this.insetTop = top;
              this.insetLeft = left;
              this.fullscreen = !!fs;
              applyInsets(top, left, fs);
              if (changed) {
                try {
                  window.dispatchEvent(new CustomEvent('spectremac:fullscreen', { detail: { fullscreen: !!fs } }));
                } catch (_) {}
              }
            }
          };
          if (document.documentElement) {
            applyInsets(\(insetTop), \(insetLeft), \(fullscreen ? "true" : "false"));
          } else {
            document.addEventListener('DOMContentLoaded', function () {
              applyInsets(window.spectreMac.insetTop, window.spectreMac.insetLeft, window.spectreMac.fullscreen);
            }, { once: true });
          }
        })();
        """
        return WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true)
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == Self.handlerName,
              message.frameInfo.isMainFrame,
              let trusted = delegate?.trustedOrigin else {
            return
        }
        let sec = message.frameInfo.securityOrigin
        let secPort = sec.port == 0 ? (sec.protocol == "https" ? 443 : 80) : sec.port
        guard sec.protocol.lowercased() == trusted.scheme,
              Self.normalizedHost(sec.host) == trusted.host,
              secPort == trusted.port else {
            return
        }
        guard let body = message.body as? [String: Any],
              let type = body["type"] as? String else {
            return
        }

        switch type {
        case "playback":
            let active = body["active"] as? Bool ?? false
            let playing = body["playing"] as? Bool ?? false
            let title = body["title"] as? String ?? ""
            let subtitle = body["subtitle"] as? String ?? ""
            delegate?.bridgeDidUpdatePlayback(active: active, playing: playing, title: title, subtitle: subtitle)
        case "toggleFullscreen":
            delegate?.bridgeRequestedToggleFullscreen()
        case "switchServer":
            delegate?.bridgeRequestedSwitchServer()
        case "openExternal":
            if let raw = body["url"] as? String,
               let url = URL(string: raw),
               let scheme = url.scheme?.lowercased(),
               (scheme == "http" || scheme == "https") {
                NSWorkspace.shared.open(url)
            }
        case "shutdownDone":
            delegate?.bridgeDidFinishShutdown()
        case "ready":
            delegate?.bridgeDidBecomeReady()
        default:
            break
        }
    }
}
