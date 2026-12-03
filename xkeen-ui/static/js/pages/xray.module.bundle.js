import '../features/routing.js';
import '../features/compat/routing.js';
import '../features/compat/routing_shell.js';
import '../features/routing_jsonc_preserve.js';
import '../features/routing_cards/ns.js?v=20260304d';
import '../features/routing_cards/ids.js?v=20260304d';
import '../features/routing_cards/common.js?v=20260304d';
import '../features/routing_cards/collapse.js?v=20260328a';
import '../features/routing_cards/dat/prefs.js?v=20260304d';
import '../features/routing_cards/dat/combo.js?v=20260304d';
import '../features/routing_cards/dat/api.js?v=20260304d';
import '../features/routing_cards/dat/card.js?v=20260304d';
import '../features/routing_cards/rules/state.js?v=20260313b';
import '../features/routing_cards/rules/model.js?v=20260329b-stage55';
import '../features/routing_cards/rules/detect.js?v=20260304j';
import '../features/routing_cards/rules/json_modal.js?v=20260304h4';
import '../features/routing_cards/rules/apply.js?v=20260329b-stage55';
import '../features/routing_cards/help_docs.js?v=20260304d';
import '../features/routing_cards/rules/fields.js?v=20260308-stage1';
import '../features/routing_cards/rules/dnd_pointer.js?v=20260308-stage3';
import '../features/routing_cards/rules/render.js?v=20260317a';
import '../features/routing_cards/rules/controls.js?v=20260317g';
import '../features/routing_cards/rules/dns_over_vless.js?v=20260905b';
import '../features/routing_cards/rules/dat_bridge.js?v=20260304h4';
import { initRoutingCards } from '../features/routing_cards.js';
import { initRoutingMobile } from '../features/routing_mobile.js';
import '../features/compat/routing_cards.js';
import '../features/local_io.js';
import '../features/compat/local_io.js';
import {
  getConfigShellApi,
  activateRoutingConfigView,
  activateInboundsConfigView,
  activateOutboundsConfigView,
} from './config_shell.shared.js';
import {
  getLogsShellApi,
  activateLogsShellView,
  deactivateLogsShellView,
} from './logs_shell.shared.js';
import { getLocalIoApi } from '../features/local_io.js';
import { getRoutingShellApi } from '../features/routing_shell.js';
import { getRoutingCardsNamespace } from '../features/routing_cards_namespace.js';
import { initCoreSources } from 'xk-core/js/features/core_source.js';

let routingBundleActivated = false;

export function activate() {
  if (!routingBundleActivated) {
    routingBundleActivated = true;
    initRoutingCards();
    initRoutingMobile();
    initCoreSources(document, 'xray');
    try { getLocalIoApi()?.init?.(); } catch (error) {}
  }

  return {
    getConfigShellApi,
    activateRoutingConfigView,
    activateInboundsConfigView,
    activateOutboundsConfigView,
    getLogsShellApi,
    activateLogsShellView,
    deactivateLogsShellView,
    getRoutingShellApi,
    getRoutingCardsNamespace,
  };
}
