"use client";
import usePracticeWorkspace from '../../components/training/usePracticeWorkspace';

import PosIcon, { menuIcon } from '../../components/PosIcon';

import { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import {
  createOrder,
  closeRegisterSession,
  createCashMovement,
  fetchAccountingAccounts,
  fetchCatalogItems,
  fetchCatalogPricingRules,
  fetchInHouseBookings,
  fetchOrder,
  fetchOrders,
  fetchRegisterSessions,
  fetchRegisters,
  fetchReceiptProfile,
  fetchSyncStatus,
  fetchTableLayout,
  holdOrder,
  mergeOrderTable,
  openRegisterSession,
  payOrder,
  resumeOrder,
  transferOrderTable,
  updateCatalogItem,
  updateCustomerDisplaySnapshot,
  updateOrder,
  updateTableLayout,
} from '../../lib/api';
import {
  applyPromotion,
  buildConfiguredLine,
  createDefaultSelections,
  getProductProfile,
  getPromotionSuggestions,
  num,
  recalcLine,
  resetPromotions,
  serializeCustomerDisplay,
  updateLineWithDiscount,
} from '../../lib/terminalProfiles';
import { resolveConditionalBasePrice } from '../../lib/conditionalPricing.mjs';
import { bookableCheckoutFolios, canEditCheckoutRouting, canSendCheckoutFolio, findCheckoutFolios, selectedCheckoutFolio } from '../../lib/checkoutFolio.mjs';
import { buildOrderWritePayload, buildPaymentWritePayload, savedModifierCartFields } from '../../lib/posPayloads.mjs';
import { loadLastReceipt, printCloseSessionPacket, printReceipt, saveLastReceipt } from '../../lib/receipt';
import { listOfflineDrafts, removeOfflineDraft, saveOfflineDraft } from '../../lib/offlineDrafts';
import { useCurrentUser } from '../../lib/useCurrentUser';
import { canAccess } from '../../lib/permissions';
import { useDialogFocus } from '../../lib/useDialogFocus';
import ManagerOverrideModal from '../../components/ManagerOverrideModal';
import { applyKeypadInput, calculatePaymentModal, rankCatalogItems, summarizeTerminalHealth } from '../../lib/ui_contracts.mjs';
import {
  ACTIVE_TABLE_ORDER_STATUSES,
  CASH_DENOMS,
  DEFAULT_SERVICE_AREAS,
  DEFAULT_TABLES,
  MAP_ELEMENT_COLORS,
  MAP_ELEMENT_SHAPES,
  ORDER_TYPE_LABELS,
  PAX_PRESETS,
  PAYPAD,
  PRIMARY_QUEUE_VIEWS,
  QUEUE_VIEW_LABELS,
  QUICK_PAY_AMOUNTS,
  QUICK_QTY,
  ROOM_CHARGE_SERVICE_TYPES,
  SECONDARY_QUEUE_VIEWS,
  TABLE_SHAPES,
  TENDER_ACCOUNT_HINTS,
  TENDER_LABELS,
  TENDERS,
  calculateCartTotals,
  editCheckoutPaymentField,
  elapsedLabel,
  emptyPayment,
  findMissingTransactionReference,
  groupPriceLabel,
  isMapVisualElement,
  itemPhotoUrl,
  lineDetailParts,
  lineGross,
  money,
  parseTableValue,
  serviceLabel,
  tableKey,
  tableValue,
  tenderRequiresTransactionReference,
  todayISO,
} from '../../lib/posWorkspace.mjs';

const ROOM_BOOKING_REQUIRED = 'Choose a verified in-house booking before sending a room charge.';

export default function PosPage() {
  const { user } = useCurrentUser();
  const searchParams = useSearchParams();
  const requestedOrderId = searchParams.get('order_id');
  const [catalog, setCatalog] = useState([]);
  const [sessions, setSessions] = useState([]);
  const [registers, setRegisters] = useState([]);
  const [accountingAccounts, setAccountingAccounts] = useState([]);
  const [orders, setOrders] = useState([]);
  const [bookingLookup, setBookingLookup] = useState({ date: '', status: 'loading', rows: [] });
  const [bookingRetry, setBookingRetry] = useState(0);
  const [sessionId, setSessionId] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('All');
  const [search, setSearch] = useState('');
  const [barcode, setBarcode] = useState('');
  const [cart, setCart] = useState([]);
  const [pricingRules, setPricingRules] = useState([]);
  const [guestName, setGuestName] = useState('');
  const [tableLabel, setTableLabel] = useState('');
  const [activeArea, setActiveArea] = useState('Lobby');
  const [tableLayout, setTableLayout] = useState({ areas: DEFAULT_SERVICE_AREAS, tables: DEFAULT_TABLES });
  const [mapEditor, setMapEditor] = useState({ editing: false, selectedId: '', draggingId: '' });
  const [mapManagerOpen, setMapManagerOpen] = useState(false);
  const [mapDraftBaseline, setMapDraftBaseline] = useState(null);
  const [terminalLayout, setTerminalLayout] = useState('map-wide');
  const [terminalScreen, setTerminalScreen] = useState('spaces');
  const [orderPane, setOrderPane] = useState('menu');
  const cartHeadingRef = useRef(null);
  const menuPanelRef = useRef(null);
  useEffect(() => {
    if (terminalScreen !== 'order') setOrderPane('menu');
  }, [terminalScreen]);

  function showOrderPane(pane) {
    setOrderPane(pane);
    requestAnimationFrame(() => {
      if (pane === 'cart') cartHeadingRef.current?.focus();
      else menuPanelRef.current?.focus();
    });
  }
  const [serviceQueueView, setServiceQueueView] = useState('priority');
  const [orderType, setOrderType] = useState('dine_in');
  const [seatCount, setSeatCount] = useState('');
  const [note, setNote] = useState('');
  const [payments, setPayments] = useState([emptyPayment()]);
  const [currentOrderId, setCurrentOrderId] = useState(null);
  const [currentOrderNo, setCurrentOrderNo] = useState('');
  const [receiptPreview, setReceiptPreview] = useState(null);
  const [receiptProfile, setReceiptProfile] = useState({});
  const [selectedLineId, setSelectedLineId] = useState(null);
  const [openSessionForm, setOpenSessionForm] = useState({ register_id: '', business_date: todayISO(), shift_name: 'AM', opening_float: '0', opening_note: '' });
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [sessionsStatus, setSessionsStatus] = useState('loading');
  const [lastReceipt, setLastReceipt] = useState(null);
  const [browserOnline, setBrowserOnline] = useState(true);
  const [offlineDrafts, setOfflineDrafts] = useState([]);
  const [authRecoveryRequired, setAuthRecoveryRequired] = useState(false);
  const [terminalHealth, setTerminalHealth] = useState(null);
  const [terminalHealthError, setTerminalHealthError] = useState('');
  const [closedSessionPacket, setClosedSessionPacket] = useState(null);
  const [paymentPad, setPaymentPad] = useState({ paymentIndex: 0, target: 'amount_received' });
  const [paymentOpen, setPaymentOpen] = useState(false);
  const paymentInFlight = useRef(false);
  const orderSaveInFlight = useRef(false);
  const createRequestId = useRef(null);
  const createDraftId = useRef(null);
  const [paymentSubmitting, setPaymentSubmitting] = useState(false);
  const paymentConfirmationUnknown = useRef(false);
  const [paymentNeedsCheck, setPaymentNeedsCheck] = useState(false);
  const [configurator, setConfigurator] = useState({ open: false, group: null, item: null, profile: null, selections: null });
  const [assignTablePrompt, setAssignTablePrompt] = useState({ open: false, targetTable: '', pax: '', groupName: '' });
  const [tableAction, setTableAction] = useState({ open: false, mode: '', table: null, order: null, groupName: '', pax: '', targetTable: '' });
  const [lineEditor, setLineEditor] = useState({ open: false, lineId: '' });
  const [availabilityOpen, setAvailabilityOpen] = useState(false);
  const [availabilitySearch, setAvailabilitySearch] = useState('');
  const [variantPicker, setVariantPicker] = useState({ open: false, label: '', items: [], action: 'order' });
  const [quickClose, setQuickClose] = useState({ open: false, closing_actual_cash: '', closing_note: '', variance_note: '', sign_off_name: '', sign_off_role: '', print_packet: true, manual_total: false, denominations: {} });
  const [moneyDrop, setMoneyDrop] = useState({ open: false, amount: '', to_accounting_financial_account_id: '', note: '', reference_no: '' });
  const [paidOut, setPaidOut] = useState({ open: false, amount: '', category: '', note: '', reference_no: '' });
  const [overrideModal, setOverrideModal] = useState({ open: false, title: '', subtitle: '' });
  const [discountApprovalUserId, setDiscountApprovalUserId] = useState(null);
  const overrideActionRef = useRef(null);
  const barcodeRef = useRef(null);
  const searchRef = useRef(null);
  const toolsMenuRef = useRef(null);

  usePracticeWorkspace({ cart, guestName, tableLabel, activeArea, terminalScreen, orderType, seatCount, note, payments, currentOrderId, currentOrderNo, sessionId, openSessionForm }, { cart: setCart, guestName: setGuestName, tableLabel: setTableLabel, activeArea: setActiveArea, terminalScreen: setTerminalScreen, orderType: setOrderType, seatCount: setSeatCount, note: setNote, payments: setPayments, currentOrderId: setCurrentOrderId, currentOrderNo: setCurrentOrderNo, sessionId: setSessionId, openSessionForm: setOpenSessionForm });

  const nativeDialogKey = assignTablePrompt.open ? 'assign-table'
    : availabilityOpen ? 'availability'
      : mapManagerOpen ? 'service-map'
        : tableAction.open ? 'table-action'
          : lineEditor.open ? 'line-editor'
            : paymentOpen ? 'payment'
              : receiptPreview ? 'receipt'
                : closedSessionPacket ? 'close-packet'
                  : variantPicker.open ? 'variant-picker'
                    : moneyDrop.open ? 'money-drop'
                      : paidOut.open ? 'paid-out'
                        : quickClose.open ? 'quick-close'
                          : configurator.open ? 'configurator' : '';
  useDialogFocus(!!nativeDialogKey, closeNativeDialogs, nativeDialogKey);

  function closeNativeDialogs() {
    setAssignTablePrompt((prev) => ({ ...prev, open: false }));
    setAvailabilityOpen(false);
    if (mapManagerOpen && mapDraftBaseline) setTableLayout(mapDraftBaseline);
    setMapDraftBaseline(null);
    setMapManagerOpen(false);
    setTableAction((prev) => ({ ...prev, open: false }));
    setLineEditor((prev) => ({ ...prev, open: false }));
    setPaymentOpen(false);
    setReceiptPreview(null);
    setClosedSessionPacket(null);
    setVariantPicker((prev) => ({ ...prev, open: false }));
    setMoneyDrop((prev) => ({ ...prev, open: false }));
    setPaidOut((prev) => ({ ...prev, open: false }));
    setQuickClose((prev) => ({ ...prev, open: false }));
    setConfigurator((prev) => ({ ...prev, open: false }));
  }

  async function loadAll({ silent = false } = {}) {
    if (!silent) {
      setLoading(true);
      setSessionsStatus('loading');
    }
    try {
      const [catalogRows, sessionRows, orderRows, registerRows, accountRows, ruleRows] = await Promise.all([
        fetchCatalogItems({ active_only: true }),
        fetchRegisterSessions({ status: 'open', limit: 50 }),
        fetchOrders({ limit: 120 }),
        fetchRegisters(true),
        fetchAccountingAccounts().catch(() => []),
        fetchCatalogPricingRules(),
      ]);
      setCatalog(Array.isArray(catalogRows) ? catalogRows : []);
      setPricingRules(Array.isArray(ruleRows) ? ruleRows : []);
      const openRows = Array.isArray(sessionRows) ? sessionRows : [];
      setSessions(openRows);
      setSessionsStatus('loaded');
      if (!sessionId && openRows[0]?.id) setSessionId(String(openRows[0].id));
      setOrders(Array.isArray(orderRows) ? orderRows : []);
      setRegisters(Array.isArray(registerRows) ? registerRows : []);
      setAccountingAccounts(Array.isArray(accountRows) ? accountRows : []);
      if (!openSessionForm.register_id && registerRows?.[0]?.id) setOpenSessionForm((prev) => ({ ...prev, register_id: String(registerRows[0].id) }));
    } catch (e) {
      setSessionsStatus('error');
      setError(e.message || 'Failed to load POS data.');
    } finally {
      if (!silent) setLoading(false);
    }
  }

  useEffect(() => {
    const lock = () => setAuthRecoveryRequired(true);
    window.addEventListener('pos:auth-recovery-required', lock);
    return () => window.removeEventListener('pos:auth-recovery-required', lock);
  }, []);
  useEffect(() => { loadAll().catch(console.error); }, []);
  useEffect(() => {
    fetchReceiptProfile().then((profile) => setReceiptProfile(profile || {})).catch(() => setReceiptProfile({}));
  }, []);
  useEffect(() => {
    const registerId = sessions.find((row) => String(row.id) === String(sessionId))?.register_id;
    setLastReceipt(loadLastReceipt({ ownerId: user?.id, registerId }));
    setOfflineDrafts(listOfflineDrafts({ ownerId: user?.id, registerId }));
  }, [sessionId, sessions, user?.id]);
  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const updateStatus = () => setBrowserOnline(window.navigator.onLine !== false);
    updateStatus();
    window.addEventListener('online', updateStatus);
    window.addEventListener('offline', updateStatus);
    return () => {
      window.removeEventListener('online', updateStatus);
      window.removeEventListener('offline', updateStatus);
    };
  }, []);
  useEffect(() => {
    if (!browserOnline) return undefined;
    let active = true;
    async function loadHealth() {
      try {
        const data = await fetchSyncStatus();
        if (!active) return;
        setTerminalHealth(data || null);
        setTerminalHealthError('');
      } catch (e) {
        if (!active) return;
        setTerminalHealthError(e.message || 'Could not read POS health.');
      }
    }
    loadHealth().catch(console.error);
    const timer = window.setInterval(() => loadHealth().catch(console.error), 30000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [browserOnline]);
  useEffect(() => {
    fetchTableLayout()
      .then((layout) => {
        const areas = Array.isArray(layout?.areas) && layout.areas.length ? layout.areas : DEFAULT_SERVICE_AREAS;
        const tables = Array.isArray(layout?.tables) ? layout.tables : DEFAULT_TABLES;
        setTableLayout({ areas, tables });
        if (!areas.includes(activeArea)) setActiveArea(areas[0] || 'Lobby');
      })
      .catch(() => setTableLayout({ areas: DEFAULT_SERVICE_AREAS, tables: DEFAULT_TABLES }));
  }, []);
  useEffect(() => { if (!requestedOrderId) return; fetchOrder(requestedOrderId).then((order) => { if (order?.id) loadOrderIntoCart(order, false); }).catch(() => {}); }, [requestedOrderId]);
  useEffect(() => {
    function onKeyDown(event) {
      const tag = document.activeElement?.tagName;
      if (paymentOpen && event.key === '+') { event.preventDefault(); addPaymentRow(); }
      if (event.key === '/' && tag !== 'INPUT' && tag !== 'TEXTAREA') { event.preventDefault(); searchRef.current?.focus(); }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') { event.preventDefault(); handleSaveDraft('draft'); }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'h') { event.preventDefault(); handleSaveDraft('held'); }
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') { event.preventDefault(); handlePay(); }
      if (event.key === 'F8') { event.preventDefault(); barcodeRef.current?.focus(); }
      if (event.key === 'F9') { event.preventDefault(); addQuickAmount(cartTotals.total); }
      if (event.key === 'Escape') { setConfigurator((prev) => ({ ...prev, open: false })); setPaymentOpen(false); setMapManagerOpen(false); setMapEditor((prev) => ({ ...prev, editing: false, draggingId: '' })); setTableAction((prev) => ({ ...prev, open: false })); setLineEditor((prev) => ({ ...prev, open: false })); setOverrideModal((prev) => ({ ...prev, open: false })); }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  });
  const categories = useMemo(() => ['Popular', 'All', ...Array.from(new Set(catalog.map((item) => item.category_name || 'Uncategorized')))], [catalog]);
  const filteredCatalog = useMemo(() => {
    if (selectedCategory === 'Popular') return rankCatalogItems(catalog.filter((item) => item.is_available !== false), { query: search, category: 'All' }).slice(0, 24);
    return rankCatalogItems(catalog, { query: search, category: selectedCategory });
  }, [catalog, selectedCategory, search]);
  const productGroups = useMemo(() => {
    const groups = new Map();
    filteredCatalog.forEach((item) => {
      const key = item.external_menu_item_id ? `external:${item.external_menu_item_id}` : `name:${item.menu_item_name || item.display_name || item.id}`;
      const label = item.menu_item_name || item.display_name || `Item ${item.id}`;
      if (!groups.has(key)) groups.set(key, { key, label, items: [] });
      groups.get(key).items.push(item);
    });
    return Array.from(groups.values()).map((group) => {
      const items = group.items.sort((a, b) => getVariantLabel(a).localeCompare(getVariantLabel(b)));
      const representative = items.find((item) => itemPhotoUrl(item)) || items[0];
      const profile = getProductProfile(representative);
      const availableItems = items.filter((item) => item.is_available !== false);
      return {
        ...group,
        items,
        availableItems,
        representative,
        photo_url: itemPhotoUrl(representative),
        is_available: availableItems.length > 0,
        has_options: availableItems.length > 1 || !!(profile?.modifier_groups || []).length || !!(profile?.bundle_choices || []).length || !!profile?.prompt_note_label,
      };
    });
  }, [filteredCatalog]);
  const availabilityRows = useMemo(() => {
    const q = availabilitySearch.trim().toLowerCase();
    return catalog
      .filter((item) => !q || `${item.display_name || ''} ${item.menu_item_name || ''} ${item.category_name || ''} ${item.variant_name || ''}`.toLowerCase().includes(q))
      .sort((a, b) => (a.category_name || '').localeCompare(b.category_name || '') || (a.menu_item_name || a.display_name || '').localeCompare(b.menu_item_name || b.display_name || ''));
  }, [availabilitySearch, catalog]);
  const currentSession = useMemo(() => sessions.find((row) => String(row.id) === String(sessionId)) || null, [sessions, sessionId]);
  const currentRegister = useMemo(() => registers.find((row) => String(row.id) === String(currentSession?.register_id || '')) || null, [registers, currentSession]);
  const currentSessionIsStale = !!currentSession && (currentSession.is_stale || currentSession.business_date !== todayISO());
  const moneyDropAccounts = useMemo(() => accountingAccounts.filter((row) => ['safe', 'bank'].includes(String(row.account_type || row.type || '').toLowerCase())), [accountingAccounts]);
  const selectedMoneyDropAccount = useMemo(() => moneyDropAccounts.find((row) => String(row.id) === String(moneyDrop.to_accounting_financial_account_id)) || null, [moneyDropAccounts, moneyDrop.to_accounting_financial_account_id]);
  const terminalHealthSummary = useMemo(() => summarizeTerminalHealth(terminalHealth, { online: browserOnline, error: terminalHealthError, offlineDraftsCount: offlineDrafts.length }), [terminalHealth, browserOnline, terminalHealthError, offlineDrafts.length]);
  const bookingDate = currentSession?.business_date || todayISO();
  const bookingStatus = bookingLookup.date === bookingDate ? bookingLookup.status : 'loading';
  const inHouseBookings = useMemo(() => bookingStatus === 'ready'
    ? bookableCheckoutFolios(bookingLookup.rows, bookingDate) : [], [bookingStatus, bookingLookup.rows, bookingDate]);
  const canManageCheckout = canEditCheckoutRouting(user);
  useEffect(() => {
    let active = true;
    if (!browserOnline) {
      setBookingLookup({ date: bookingDate, status: 'offline', rows: [] });
      return undefined;
    }
    setBookingLookup({ date: bookingDate, status: 'loading', rows: [] });
    fetchInHouseBookings({ stay_date: bookingDate, active_only: true, limit: 100 })
      .then((rows) => { if (active) setBookingLookup({ date: bookingDate, status: Array.isArray(rows) ? 'ready' : 'error', rows }); })
      .catch(() => { if (active) setBookingLookup({ date: bookingDate, status: 'error', rows: [] }); });
    return () => { active = false; };
  }, [bookingDate, bookingRetry, browserOnline]);
  useEffect(() => {
    const cartItems = cart.map((line) => catalog.find((item) => String(item.id) === String(line.catalog_item_id))).filter((item) => item && item.is_active !== false && item.is_available !== false);
    const cartTags = new Set(cartItems.flatMap((item) => item.pricing_tags || []));
    const hasDrink = cartItems.some((item) => item.pricing_role === 'drink');
    setCart((prev) => {
      let changed = false;
      const next = prev.map((line) => {
        const item = catalog.find((candidate) => String(candidate.id) === String(line.catalog_item_id));
        if (!item) return line;
        const profile = getProductProfile(item);
        const groups = [...(line.metadata?.groups || []), ...(line.metadata?.bundles || [])];
        const modifierDelta = groups.flatMap((g) => g.selections || []).reduce((sum, opt) => sum + num(opt.price_delta), 0);
        const base = resolveConditionalBasePrice(item, cartItems, pricingRules);
        const price = Math.round((base + modifierDelta) * 100) / 100;
        if (num(line.price) === price && num(line.base_price) === base) return line;
        changed = true;
        return recalcLine({ ...line, base_price: base, price });
      });
      return changed ? next : prev;
    });
  }, [catalog, cart, pricingRules]);
  const cartTotals = useMemo(() => calculateCartTotals(cart), [cart]);
  const orderItemCount = cart.reduce((total, line) => total + num(line.quantity), 0);
  const totalApplied = useMemo(() => payments.reduce((sum, row) => sum + num(row.amount_applied), 0), [payments]);
  const folioApplied = useMemo(() => payments.filter((row) => row.tender_type === 'room_charge').reduce((sum, row) => sum + num(row.amount_applied), 0), [payments]);
  const heldOrders = useMemo(() => orders.filter((row) => row.status === 'held' || row.status === 'draft'), [orders]);
  const selectedLine = useMemo(() => cart.find((row) => row.local_id === selectedLineId) || null, [cart, selectedLineId]);
  const totalChange = useMemo(() => payments.reduce((sum, row) => sum + Math.max(num(row.amount_received) - num(row.amount_applied), 0), 0), [payments]);
  const paymentSummary = useMemo(() => calculatePaymentModal(cartTotals.total, payments), [cartTotals.total, payments]);
  const missingTransactionReference = findMissingTransactionReference(payments);
  const emptySplitPayment = payments.length > 1 && payments.some((row) => num(row.amount_applied) <= 0);
  const missingCheckoutFolio = payments.some((row) => !canSendCheckoutFolio(row, inHouseBookings, canManageCheckout));
  const splitRemaining = Math.max(0, Number(paymentSummary.remaining.toFixed(2)));
  const canAddRemaining = paymentSummary.applied > 0 && splitRemaining > 0;
  const activePayment = payments[paymentPad.paymentIndex] || payments[0] || emptyPayment();
  const promoSuggestions = useMemo(() => getPromotionSuggestions(cart, orderType), [cart, orderType]);
  const tableStatus = useMemo(() => {
    const map = {};
    orders.filter((order) => ACTIVE_TABLE_ORDER_STATUSES.includes(order.status)).forEach((order) => {
      if (!order.table_label) return;
      map[tableKey(order.service_area || '', order.table_label)] = order;
      if (!order.service_area) map[order.table_label] = order;
    });
    return map;
  }, [orders]);
  const serviceAreas = useMemo(() => {
    const areas = Array.isArray(tableLayout.areas) && tableLayout.areas.length ? tableLayout.areas : DEFAULT_SERVICE_AREAS;
    return DEFAULT_SERVICE_AREAS.filter((area) => areas.includes(area)).concat(areas.filter((area) => !DEFAULT_SERVICE_AREAS.includes(area)));
  }, [tableLayout.areas]);
  const mapServiceTables = useMemo(() => (tableLayout.tables || []).filter((table) => !isMapVisualElement(table)), [tableLayout.tables]);
  const areaTables = useMemo(() => mapServiceTables.filter((table) => table.area === activeArea), [activeArea, mapServiceTables]);
  const areaMapElements = useMemo(() => (tableLayout.tables || []).filter((item) => item.area === activeArea && isMapVisualElement(item)), [activeArea, tableLayout.tables]);
  const availableAssignmentTables = useMemo(() => mapServiceTables.filter((table) => {
    const activeOrder = tableStatus[tableValue(table)] || tableStatus[table.code];
    if (!activeOrder) return true;
    return currentOrderId && String(activeOrder.id) === String(currentOrderId);
  }), [currentOrderId, mapServiceTables, tableStatus]);
  const needsTableAssignment = orderType === 'dine_in' && !String(tableLabel || '').trim();
  const selectedMapTable = useMemo(() => (tableLayout.tables || []).find((table) => table.id === mapEditor.selectedId) || null, [mapEditor.selectedId, tableLayout.tables]);
  const serviceQueueItems = useMemo(() => {
    const tableAreaByCode = new Map(mapServiceTables.map((table) => [table.code, table.area]));
    const openRows = orders.filter((order) => ACTIVE_TABLE_ORDER_STATUSES.includes(order.status));
    const orderRows = openRows.map((order) => {
      const area = order.service_area || tableAreaByCode.get(order.table_label) || (order.order_type === 'room_service' ? 'Room Service' : order.order_type === 'takeout' ? 'Takeout' : 'Unassigned');
      const openedAt = order.created_at || order.opened_at || order.business_date;
      const ageMinutes = openedAt ? Math.max(0, Math.floor((Date.now() - new Date(openedAt).getTime()) / 60000)) : 0;
      const unpaid = num(order.balance_due ?? order.total_amount, 0);
      const status = order.kitchen_status || order.status || 'open';
      let priority = ageMinutes;
      if (['draft', 'open', 'sent'].includes(status)) priority += 40;
      if (order.status === 'held') priority += 25;
      if (unpaid > 0) priority += 15;
      if (['served', 'paid', 'closed'].includes(status)) priority -= 30;
      const label = serviceLabel(status, order.status);
      const urgency = priority > 70 ? 'urgent' : priority > 35 ? 'watch' : 'normal';
      return { kind: 'order', order, area, name: order.table_label || ORDER_TYPE_LABELS[order.order_type] || 'Walk-in', guest: order.guest_name || '', pax: order.seat_count || '', status, statusLabel: label, unpaid, ageMinutes, priority, urgency };
    });
    const emptyTableRows = mapServiceTables.map((table) => {
      const activeOrder = tableStatus[tableValue(table)] || tableStatus[table.code];
      return { kind: 'table', table, area: table.area, name: table.code, guest: activeOrder?.guest_name || '', pax: activeOrder?.seat_count || table.seats, status: activeOrder ? activeOrder.status : 'empty', statusLabel: activeOrder ? serviceLabel(activeOrder.status, activeOrder.status) : 'Available', unpaid: num(activeOrder?.total_amount, 0), ageMinutes: 0, priority: activeOrder ? 20 : -10, urgency: activeOrder ? 'watch' : 'normal' };
    });
    let rows = serviceQueueView === 'all_tables' ? emptyTableRows : orderRows;
    if (serviceQueueView === 'this_area') rows = rows.filter((row) => row.area === activeArea);
    if (serviceQueueView === 'held') rows = rows.filter((row) => row.status === 'held');
    if (serviceQueueView === 'unpaid') rows = rows.filter((row) => row.unpaid > 0);
    if (serviceQueueView === 'all_open') rows = orderRows;
    rows.sort((a, b) => serviceQueueView === 'oldest' ? b.ageMinutes - a.ageMinutes : serviceQueueView === 'newest' ? a.ageMinutes - b.ageMinutes : b.priority - a.priority);
    return rows;
  }, [activeArea, mapServiceTables, orders, serviceQueueView, tableStatus]);
  const selectedConfigGroups = configurator.profile ? [...(configurator.profile.modifier_groups || []), ...(configurator.profile.bundle_choices || [])] : [];
  const configuratorTotal = useMemo(() => {
    if (!configurator.item || !configurator.selections) return 0;
    let unit = num(configurator.item.price);
    selectedConfigGroups.forEach((group) => {
      const current = configurator.selections.selected[group.id];
      (group.options || []).forEach((option) => {
        const picked = group.mode === 'multi' ? Array.isArray(current) && current.includes(option.label) : current === option.label;
        if (picked) unit += num(option.price_delta);
      });
    });
    return Math.max(1, num(configurator.selections.quantity, 1)) * unit;
  }, [configurator.item, configurator.selections, selectedConfigGroups]);
  useEffect(() => {
    if (typeof window === 'undefined') return;
    // One-way migration cleanup for the obsolete browser-side display snapshot.
    localStorage.removeItem(['pos', 'customer', 'display'].join('_'));
  }, []);

  useEffect(() => {
    const snapshot = serializeCustomerDisplay({ cart, totals: cartTotals, guestName, tableLabel, orderType, currentOrderNo });
    const timer = window.setTimeout(() => updateCustomerDisplaySnapshot(snapshot).catch(() => {}), 250);
    return () => window.clearTimeout(timer);
  }, [cart, cartTotals, guestName, tableLabel, orderType, currentOrderNo]);

  function closeToolsMenu() {
    if (toolsMenuRef.current) toolsMenuRef.current.open = false;
  }
  function openCustomerDisplay() { closeToolsMenu(); window.open('/customer-display?channel=main', '_blank', 'width=900,height=700'); }
  function openMapManager() {
    closeToolsMenu();
    setMapDraftBaseline(structuredClone(tableLayout));
    setMapManagerOpen(true);
    setMapEditor((prev) => ({ ...prev, editing: true, draggingId: '' }));
  }
  function discardMapLayout() {
    if (mapDraftBaseline) setTableLayout(mapDraftBaseline);
    setMapDraftBaseline(null);
    setMapManagerOpen(false);
    setMapEditor({ editing: false, selectedId: '', draggingId: '' });
  }
  function queueManagerOverride({ title, subtitle, onApproved }) { overrideActionRef.current = onApproved; setOverrideModal({ open: true, title, subtitle }); }
  async function handleOverrideApproved(user) { const action = overrideActionRef.current; overrideActionRef.current = null; if (action) await action(user); }
  function requestDiscountApproval(nextDiscount, applyFn) {
    const gross = selectedLine ? lineGross(selectedLine) : cartTotals.total;
    const requiresOverride = num(nextDiscount) > 0 && (num(nextDiscount) > 500 || (gross > 0 && (num(nextDiscount) / gross) > 0.10));
    if (!requiresOverride) return applyFn();
    queueManagerOverride({ title: 'Manager Override Needed', subtitle: 'Discounts above 10% or above ₱500 require a manager or owner login.', onApproved: (user) => { setDiscountApprovalUserId(user?.id || null); applyFn(user); } });
  }

  function openConfiguratorForItem(item, group = null) {
    const profile = getProductProfile(item);
    setConfigurator({ open: true, group, item, profile, selections: createDefaultSelections(profile) });
  }
  function getVariantLabel(item) { return item?.variant_name || item?.sku_code || item?.display_name || item?.menu_item_name || `Item ${item?.id || ''}`; }
  function chooseProductGroup(group) {
    const items = (group.availableItems?.length ? group.availableItems : group.items || []).filter((item) => item.is_available !== false);
    if (!items.length) return setNotice(`${group.label} is sold out. Restore it from Tools > Menu Availability.`);
    openConfiguratorForItem(items[0], { ...group, items });
  }
  function groupForCatalogItem(item) {
    if (!item) return null;
    const items = catalog.filter((candidate) => (
      item.external_menu_item_id
        ? String(candidate.external_menu_item_id || '') === String(item.external_menu_item_id)
        : String(candidate.menu_item_name || candidate.display_name || candidate.id) === String(item.menu_item_name || item.display_name || item.id)
    )).sort((a, b) => getVariantLabel(a).localeCompare(getVariantLabel(b)));
    return { key: item.external_menu_item_id ? `external:${item.external_menu_item_id}` : `name:${item.menu_item_name || item.display_name || item.id}`, label: item.menu_item_name || item.display_name || `Item ${item.id}`, items, availableItems: items.filter((row) => row.is_available !== false), representative: item, photo_url: itemPhotoUrl(item), is_available: items.some((row) => row.is_available !== false), has_options: items.length > 1 };
  }
  function selectionsFromLine(line, profile) {
    const defaults = createDefaultSelections(profile);
    const selected = { ...defaults.selected };
    const allGroups = [...(profile?.modifier_groups || []), ...(profile?.bundle_choices || [])];
    [...(line?.metadata?.groups || []), ...(line?.metadata?.bundles || [])].forEach((stored) => {
      const group = allGroups.find((candidate) => candidate.id === stored.id);
      if (!group) return;
      const labels = (stored.selections || []).map((option) => option.label).filter(Boolean);
      selected[stored.id] = group.mode === 'multi' ? labels : (labels[0] || '');
    });
    const configuredLabels = new Set(allGroups.map((group) => `${group.label}:`));
    const freeNote = String(line?.note || '').split(' · ').filter((part) => !Array.from(configuredLabels).some((prefix) => part.startsWith(prefix))).join(' · ');
    return { selected, custom_note: freeNote, quantity: Math.max(1, num(line?.quantity, 1)) };
  }
  function openConfiguratorForLine(line) {
    const item = catalog.find((candidate) => String(candidate.id) === String(line.catalog_item_id));
    if (!item) return setLineEditor({ open: true, lineId: line.local_id });
    const profile = getProductProfile(item);
    setSelectedLineId(line.local_id);
    setConfigurator({ open: true, group: groupForCatalogItem(item), item, profile, selections: selectionsFromLine(line, profile), editLineId: line.local_id });
  }
  function lineSignature(line) {
    return JSON.stringify({ catalog_item_id: line.catalog_item_id, price: num(line.price), note: line.note || '', name: line.name || '', customer_display_name: line.customer_display_name || '' });
  }
  function addConfiguredItem(item, profile, selections) {
    const nextLine = buildConfiguredLine(item, profile, selections, () => crypto.randomUUID());
    if (configurator.editLineId) {
      setCart((prev) => prev.map((line) => line.local_id === configurator.editLineId ? recalcLine({ ...nextLine, local_id: line.local_id, manual_discount_amount: num(line.manual_discount_amount), promo_discount_amount: num(line.promo_discount_amount), discount_amount: num(line.discount_amount), applied_promo_code: line.applied_promo_code }) : line));
      setConfigurator({ open: false, group: null, item: null, profile: null, selections: null, editLineId: null });
      setNotice(`Updated ${nextLine.name}.`);
      return;
    }
    const signature = lineSignature(nextLine);
    setCart((prev) => {
      const existing = prev.find((line) => lineSignature(line) === signature);
      if (!existing) return [...prev, nextLine];
      return prev.map((line) => line.local_id === existing.local_id ? recalcLine({ ...line, quantity: num(line.quantity) + num(nextLine.quantity, 1) }) : line);
    });
    setConfigurator({ open: false, group: null, item: null, profile: null, selections: null, editLineId: null });
    setNotice(`Added ${item.display_name}.`);
  }
  async function setItemAvailability(item, isAvailable) {
    setError('');
    try {
      const updated = await updateCatalogItem(item.id, { is_available: isAvailable });
      setCatalog((prev) => prev.map((row) => row.id === item.id ? updated : row));
      setNotice(`${updated.display_name || updated.menu_item_name} marked ${isAvailable ? 'available' : 'sold out'}.`);
    } catch (e) {
      setError(e.message || 'Manager permission is required to update menu availability.');
    }
  }
  function updateLine(localId, patch) { setCart((prev) => prev.map((row) => row.local_id === localId ? recalcLine({ ...row, ...patch }) : row)); }
  function updateQty(localId, delta) { setCart((prev) => prev.map((row) => row.local_id === localId ? recalcLine({ ...row, quantity: Math.max(1, num(row.quantity) + delta) }) : row)); }
  function setQty(localId, qty) { updateLine(localId, { quantity: Math.max(1, num(qty, 1)) }); }
  function removeLine(localId) { setCart((prev) => prev.filter((row) => row.local_id !== localId)); if (selectedLineId === localId) setSelectedLineId(null); }
  function selectTender(index, tenderType) {
    setPayments((prev) => prev.map((item, i) => i === index ? {
      ...item,
      tender_type: tenderType,
      // Switching method must not carry the previous clearing or drawer account.
      accounting_financial_account_id: tenderType === 'cash' ? String(currentRegister?.accounting_financial_account_id || '') : (tenderType === item.tender_type ? item.accounting_financial_account_id : ''),
      amount_received: tenderType === 'room_charge' ? '0' : tenderType === item.tender_type ? item.amount_received : '',
      reference_no: tenderType === item.tender_type ? item.reference_no : '',
      cash_apply_manual: tenderType === item.tender_type && item.cash_apply_manual,
      ...(tenderType === item.tender_type ? {} : {
        room_charge_room_number: '', room_charge_guest_label: '', room_charge_booking_snapshot_id: '',
        room_charge_beds24_booking_id: '', room_charge_picker_query: '', manual_folio: false,
        room_charge_bill_to: '', room_charge_note: '',
      }),
      room_charge_booking_date: item.room_charge_booking_date || currentSession?.business_date || todayISO(),
      room_charge_service_date: item.room_charge_service_date || currentSession?.business_date || todayISO(),
      room_charge_order_source: tenderType === 'room_charge' ? (orderType === 'room_service' ? 'room_service' : 'restaurant') : item.room_charge_order_source,
    } : item));
    setPaymentPad({ paymentIndex: index, target: tenderType === 'room_charge' ? 'amount_applied' : 'amount_received' });
  }
  function fillSingleTenderAmount(index, exactCash = false) {
    setPayments((prev) => prev.length === 1 ? prev.map((row, i) => i === index ? {
      ...row,
      amount_applied: String(cartTotals.total),
      ...(exactCash && row.tender_type === 'cash' ? { amount_received: String(cartTotals.total), cash_apply_manual: false } : {}),
    } : row) : prev);
  }
  function remainingForPayment(rows, index) {
    if (rows.length < 2 || rows.some((row) => num(row.amount_applied) < 0)) return null;
    const row = rows[index];
    const otherCents = rows.reduce((sum, entry, i) => sum + (i === index ? 0 : Math.round(num(entry.amount_applied) * 100)), 0);
    const cents = Math.round(num(cartTotals.total) * 100) - otherCents;
    if (cents <= 0 || cents === Math.round(num(row.amount_applied) * 100)) return null;
    // Do not imply cash was collected, or override a recorded received amount.
    const received = String(row.amount_received ?? '').trim();
    const receivedCents = Math.round(num(received) * 100);
    if (row.tender_type === 'cash' && receivedCents < cents) return null;
    if (row.tender_type !== 'cash' && row.tender_type !== 'room_charge' && received && receivedCents !== cents) return null;
    return (cents / 100).toFixed(2);
  }
  function fitRemainingPayment(index) {
    setPayments((prev) => {
      const remaining = remainingForPayment(prev, index);
      return remaining === null ? prev : prev.map((row, i) =>
        i === index ? editCheckoutPaymentField(row, 'amount_applied', remaining, { singleTender: false, orderTotal: cartTotals.total }) : row);
    });
  }
  function removePaymentRow(index) {
    setPayments((prev) => prev.length > 1 ? prev.filter((_, i) => i !== index) : prev);
    setPaymentPad((prev) => ({
      ...prev,
      paymentIndex: prev.paymentIndex > index ? prev.paymentIndex - 1 : Math.min(prev.paymentIndex, Math.max(0, payments.length - 2)),
    }));
  }
  function addPaymentRow() { setPayments((prev) => [...prev, emptyPayment('', '')]); setPaymentPad((prev) => ({ ...prev, paymentIndex: payments.length })); }
  function roomChargeFieldsForBooking(booking) {
    if (!booking) return {};
    return {
      room_charge_booking_snapshot_id: String(booking.id || ''),
      room_charge_booking_date: booking.stay_date || currentSession?.business_date || todayISO(),
      room_charge_service_date: currentSession?.business_date || todayISO(),
      room_charge_room_number: booking.room_number || '',
      room_charge_guest_label: booking.guest_label || booking.guest_name || '',
      room_charge_beds24_booking_id: booking.beds24_booking_id || '',
      room_charge_picker_query: `${booking.room_number || ''} ${booking.guest_label || booking.guest_name || ''}`.trim(),
    };
  }
  function chooseRoomServiceBooking(booking) {
    if (!booking) return;
    setActiveArea('Room Service');
    setOrderType('room_service');
    setTableLabel(booking.room_number || 'Room Service');
    setGuestName(booking.guest_label || booking.guest_name || '');
    setSeatCount('');
    setTerminalScreen('order');
    setNotice(`Room service order set for ${booking.room_number} · ${booking.guest_label || booking.guest_name || 'Guest'}.`);
  }
  function addRemainingTender(tenderType) {
    if (!canAddRemaining) return;
    const amount = splitRemaining;
    const nextIndex = payments.length;
    setPayments((prev) => [...prev, {
      ...emptyPayment(amount, tenderType === 'cash' ? currentRegister?.accounting_financial_account_id || '' : ''),
      tender_type: tenderType,
      amount_received: tenderType === 'room_charge' ? '0' : String(amount),
      room_charge_booking_date: currentSession?.business_date || todayISO(),
      room_charge_service_date: currentSession?.business_date || todayISO(),
      room_charge_order_source: tenderType === 'room_charge' ? (orderType === 'room_service' ? 'room_service' : 'restaurant') : 'room_service',
    }]);
    setPaymentPad({ paymentIndex: nextIndex, target: tenderType === 'room_charge' ? 'amount_applied' : 'amount_received' });
  }
  function clearCart() {
    createRequestId.current = null;
    createDraftId.current = null;
    paymentConfirmationUnknown.current = false;
    setPaymentNeedsCheck(false);
    setCart([]); setGuestName(''); setTableLabel(''); setSeatCount(''); setOrderType(currentRegister?.default_order_type || 'dine_in'); setNote(''); setPayments([emptyPayment('', currentRegister?.accounting_financial_account_id || '')]); setCurrentOrderId(null); setCurrentOrderNo(''); setSelectedLineId(null); setDiscountApprovalUserId(null);
  }
  function beginOrderContext({ area = activeArea, label = '', pax = '', guest = '', type = 'dine_in' } = {}) {
    clearCart();
    setActiveArea(area);
    setTableLabel(label);
    setSeatCount(pax ? String(pax) : '');
    setGuestName(guest || '');
    setOrderType(type);
    setTerminalScreen('order');
  }
  function beginUnassignedDineInOrder() {
    const area = ['Room Service', 'Takeout'].includes(activeArea) ? 'Lobby' : activeArea;
    beginOrderContext({ area, label: '', pax: '', guest: '', type: 'dine_in' });
    setNotice('Add items now. Pay while the guest is present, or assign a table before holding/saving.');
  }
  function openAssignTablePrompt() {
    setAssignTablePrompt({
      open: true,
      targetTable: tableLabel || '',
      pax: seatCount || '',
      groupName: guestName || '',
    });
  }
  function closeAssignTablePrompt() {
    setAssignTablePrompt({ open: false, targetTable: '', pax: '', groupName: '' });
  }
  function assignSelectedTable() {
    setError('');
    const parsedTarget = parseTableValue(assignTablePrompt.targetTable);
    const targetTable = parsedTarget.code;
    const targetArea = parsedTarget.area;
    if (!targetTable) return setError('Choose a table before continuing.');
    const activeOrder = tableStatus[tableKey(targetArea, targetTable)] || tableStatus[targetTable];
    if (activeOrder && (!currentOrderId || String(activeOrder.id) !== String(currentOrderId))) {
      return setError('That table already has an active order. Choose an available table or merge from Spaces.');
    }
    const table = mapServiceTables.find((row) => row.area === targetArea && row.code === targetTable) || mapServiceTables.find((row) => row.code === targetTable);
    setActiveArea(targetArea || table?.area || activeArea);
    setTableLabel(targetTable);
    setSeatCount(assignTablePrompt.pax ? String(assignTablePrompt.pax) : '');
    setGuestName(assignTablePrompt.groupName || guestName || '');
    setOrderType('dine_in');
    closeAssignTablePrompt();
    setNotice(`Assigned order to ${targetTable}.`);
  }
  function ensureTableAssigned(actionLabel = 'continue') {
    if (!needsTableAssignment) return true;
    setPaymentOpen(false);
    setError(`Assign a table before ${actionLabel}.`);
    openAssignTablePrompt();
    return false;
  }
  function ensureTableBeforeLeaving(actionLabel = 'leaving this order') {
    if (!needsTableAssignment || !cart.length) return true;
    setPaymentOpen(false);
    setError(`Assign a table before ${actionLabel}, or take payment/clear the order while the guest is present.`);
    openAssignTablePrompt();
    return false;
  }
  function returnToSpaces() {
    setError('');
    if (!ensureTableBeforeLeaving('leaving this order')) return;
    setTerminalScreen('spaces');
  }
  function exitTerminal() {
    setError('');
    if (!ensureTableBeforeLeaving('exiting POS')) return;
    window.location.href = '/dashboard';
  }
  async function requestFullScreen() {
    if (typeof document === 'undefined') return;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen?.();
        return;
      }
      await document.documentElement.requestFullscreen?.();
    } catch {
      setNotice('Full screen is not available in this browser. You can still use POS normally.');
    }
  }
  function openPaymentTerminal() {
    setError('');
    if (!cart.length) return setError('Add at least one item to the cart.');
    setPaymentPad({ paymentIndex: 0, target: payments[0]?.tender_type === 'room_charge' ? 'amount_applied' : 'amount_received' });
    setPaymentOpen(true);
  }

  async function handleOpenSession(event) {
    event.preventDefault(); setError(''); setNotice('');
    try { await openRegisterSession({ ...openSessionForm, register_id: Number(openSessionForm.register_id), opening_float: num(openSessionForm.opening_float) }); setNotice('Register session opened.'); await loadAll({ silent: true }); } catch (e) { setError(e.message || 'Failed to open session.'); }
  }
  function buildOrderPayload() {
    return buildOrderWritePayload({
      sessionId, discountApprovalUserId, orderType, guestName, activeArea,
      tableLabel, seatCount, note, cart,
    });
  }
  function likelyConnectionError(err) {
    return !browserOnline || /failed to fetch|network|load failed|connection|offline|timeout/i.test(String(err?.message || ''));
  }
  function buildOfflineDraftSnapshot(reason = 'manual') {
    return {
      reason,
      ...(createDraftId.current ? { id: createDraftId.current, client_request_id: createRequestId.current } : {}),
      current_order_id: currentOrderId || null,
      register_session_id: sessionId || '',
      session_label: currentSession?.session_code || '',
      order_type: orderType,
      guest_name: guestName || '',
      table_label: tableLabel || '',
      seat_count: seatCount || '',
      active_area: activeArea,
      note: note || '',
      current_order_no: currentOrderNo || '',
      cart,
      payments,
      totals: cartTotals,
    };
  }
  function refreshOfflineDrafts() {
    setOfflineDrafts(listOfflineDrafts({ ownerId: user?.id, registerId: currentSession?.register_id }));
  }
  function saveCurrentOfflineDraft(reason = 'manual') {
    if (!cart.length) {
      setError('Add at least one item before saving an offline draft.');
      return null;
    }
    try {
      const draft = saveOfflineDraft(buildOfflineDraftSnapshot(reason), { ownerId: user?.id, ownerLabel: user?.display_name || user?.username || '', registerId: currentSession?.register_id || null });
      refreshOfflineDrafts();
      setNotice(`Offline emergency draft saved locally at ${new Date(draft.saved_at).toLocaleTimeString()}. Restore it when the POS connection is back.`);
      return draft;
    } catch {
      // An offline cashier cannot rely on browser storage in private mode,
      // under quota pressure, or when the device blocks localStorage.
      setError('The offline draft could not be saved on this device. Keep this screen open and record the order manually. Do not assume it has been stored.');
      return null;
    }
  }
  function restoreOfflineDraft(draft) {
    if (!draft) return;
    if (draft.client_request_id && (draft.ownership_mismatch || String(draft.register_session_id) !== String(sessionId))) return setError('This pending creation belongs to another operator or shift. Verify Orders with the supervisor before retrying.');
    if (draft.ownership_mismatch && !window.confirm('This draft was saved by another operator or register. Restore it only after confirming ownership and handover.')) return;
    const uncertainPayment = draft.reason === 'payment-connection-failed' || draft.reason === 'payment-submitting';
    if (!draft.client_request_id && (draft.current_order_no || draft.current_order_id || /^connection-failed-/.test(draft.reason || ''))) return setError('This older draft may already exist on the server. Open Orders and verify before making a new ticket.');
    createRequestId.current = draft.client_request_id || null;
    createDraftId.current = draft.client_request_id ? draft.id : null;
    paymentConfirmationUnknown.current = uncertainPayment;
    setPaymentNeedsCheck(uncertainPayment);
    setCart(Array.isArray(draft.cart) ? draft.cart : []);
    setPayments(Array.isArray(draft.payments) && draft.payments.length ? draft.payments : [emptyPayment('', currentRegister?.accounting_financial_account_id || '')]);
    setGuestName(draft.guest_name || '');
    setTableLabel(draft.table_label || '');
    setSeatCount(draft.seat_count || '');
    setActiveArea(draft.active_area || activeArea || 'Lobby');
    setOrderType(draft.order_type || currentRegister?.default_order_type || 'dine_in');
    setNote(draft.note || '');
    setCurrentOrderId(null);
    setCurrentOrderNo('');
    setSelectedLineId(null);
    setPaymentOpen(false);
    setTerminalScreen('order');
    setNotice(uncertainPayment ? 'Offline draft restored. Payment was not confirmed; verify Orders before taking payment.' : 'Offline draft restored. Review the cart, session, table, and tender before saving or taking payment.');
  }
  function deleteOfflineDraft(id) {
    removeOfflineDraft(id);
    refreshOfflineDrafts();
    setNotice('Offline draft removed from this device.');
  }
  async function saveOrUpdateOrder() {
    const payload = buildOrderPayload();
    if (currentOrderId) return updateOrder(currentOrderId, payload);
    if (!createRequestId.current) {
      if (!globalThis.crypto?.randomUUID) throw new Error('Secure request identity is unavailable on this device. Verify POS connection before submitting.');
      createRequestId.current = globalThis.crypto.randomUUID();
      createDraftId.current = 'order-create-' + createRequestId.current;
    }
    // Persist before issuing any network request; failure must stop creation.
    saveOfflineDraft(buildOfflineDraftSnapshot('order-creation-pending'), {ownerId:user?.id, ownerLabel:user?.display_name || user?.username || '', registerId:currentSession?.register_id || null});
    const created = await createOrder({...payload, client_request_id:createRequestId.current});
    setCurrentOrderId(created.id); setCurrentOrderNo(created.order_no); return created;
  }
  function finishCreationRecovery() {
    if (createDraftId.current) {
      try { removeOfflineDraft(createDraftId.current); refreshOfflineDrafts(); } catch { /* retained retry identity remains safe */ }
    }
  }
  async function handleSaveDraft(status) {
    if (authRecoveryRequired || paymentInFlight.current || orderSaveInFlight.current || paymentConfirmationUnknown.current) return;
    setError(''); setNotice('');
    if (!sessionId) return setError('Open or select a register session first.');
    if (!cart.length) return setError('Add at least one item to the cart.');
    if (!ensureTableAssigned(status === 'held' ? 'holding this dine-in order' : 'saving this dine-in order')) return;
    if (!browserOnline) {
      saveCurrentOfflineDraft(`offline-${status}`);
      return;
    }
    orderSaveInFlight.current = true;
    try { const order = await saveOrUpdateOrder(); if (!['draft','held','open','sent','served','unpaid'].includes(order.status)) { setError('This request already exists as order ' + order.order_no + ' (' + order.status + '). Check Orders; do not submit a new ticket.'); return; } if (status === 'held') { if (order.status !== 'held') await holdOrder(order.id); setNotice(`Order ${order.order_no} held.`); } else setNotice(`Draft order ${order.order_no} saved.`); finishCreationRecovery(); clearCart(); setTerminalScreen('spaces'); await loadAll({ silent: true }); } catch (e) { if (likelyConnectionError(e)) { saveCurrentOfflineDraft(`connection-failed-${status}`); return; } setError(e.message || 'Failed to save order.'); } finally { orderSaveInFlight.current = false; }
  }
  async function handlePay() {
    if (authRecoveryRequired || paymentInFlight.current || paymentConfirmationUnknown.current || orderSaveInFlight.current) return;
    setError(''); setNotice('');
    if (!sessionId) return setError('Open or select a register session first.');
    if (!cart.length) return setError('Add at least one item to the cart.');
    const missingReference = findMissingTransactionReference(payments);
    if (missingReference) return setError(`Enter the ${TENDER_LABELS[missingReference.tender_type] || 'payment'} transaction reference before taking payment.`);
    if (!browserOnline) {
      const draft = saveCurrentOfflineDraft('payment-blocked-offline');
      return setError(draft
        ? 'POS connection is offline. The cart was saved locally, but payment and room-charge posting must wait until the server is reachable.'
        : 'POS is offline and the cart could not be saved to this device. Keep this screen open; do not accept payment or assume the order is recorded.');
    }
    if (payments.some((row) => !canSendCheckoutFolio(row, inHouseBookings, canManageCheckout))) return setError(ROOM_BOOKING_REQUIRED);
    if (payments.length > 1 && payments.some((row) => num(row.amount_applied) <= 0)) return setError('Each payment needs an amount. Enter the amount or remove the unused payment.');
    if (Math.abs(totalApplied - cartTotals.total) > 0.01) return setError('Applied payment must equal cart total.');
    paymentInFlight.current = true;
    setPaymentSubmitting(true);
    try {
      const order = await saveOrUpdateOrder();
      if (order.creation_replayed || !['draft','held','open','sent','served','unpaid'].includes(order.status)) {
        paymentConfirmationUnknown.current = true;
        setPaymentNeedsCheck(true);
        return setError('This request already exists as order ' + order.order_no + ' (' + order.status + '). Verify Orders before taking payment.');
      }
      if (createDraftId.current) {
        saveOfflineDraft({...buildOfflineDraftSnapshot('payment-submitting'), current_order_id:order.id, current_order_no:order.order_no}, {ownerId:user?.id, ownerLabel:user?.display_name || user?.username || '', registerId:currentSession?.register_id || null});
      }
      const settled = await payOrder(order.id, buildPaymentWritePayload({
        payments, note, orderType, currentSession,
      }));
      const receipt = { ...settled, receipt_profile: receiptProfile };
      setReceiptPreview(receipt); saveLastReceipt(receipt, { ownerId: user?.id, registerId: currentSession?.register_id }); setLastReceipt(receipt); setPaymentOpen(false); setNotice(settled.status === 'folio_pending' ? `Order ${order.order_no} finalized to pending folio.` : `Order ${order.order_no} paid.`); finishCreationRecovery(); clearCart(); setTerminalScreen('spaces'); await loadAll({ silent: true });
    } catch (e) {
      if ([401, 428].includes(e?.status)) {
        // The order may exist even when checkout was rejected; preserve the
        // cart and require an Orders check rather than attempting payment.
        paymentConfirmationUnknown.current = true;
        setPaymentNeedsCheck(true);
        setAuthRecoveryRequired(true);
        return;
      }
      if (likelyConnectionError(e) || e?.status === 408 || Number(e?.status) >= 500) {
        paymentConfirmationUnknown.current = true;
        setPaymentNeedsCheck(true);
        const draft = saveCurrentOfflineDraft('payment-connection-failed');
        return setError(draft
          ? 'Connection failed before payment could be confirmed. The cart was saved locally; verify Orders before taking payment again.'
          : 'Connection failed before payment could be confirmed and the offline draft could not be saved. Keep this screen open and verify Orders before taking payment again.');
      }
      setError(e.message || 'Failed to pay order.');
    } finally {
      paymentInFlight.current = false;
      setPaymentSubmitting(false);
    }
  }
  function openQuickClose() {
    if (!currentSession?.id) return setError('Select an open session first.');
    closeToolsMenu();
    setQuickClose({
      open: true,
      closing_actual_cash: String(currentSession.closing_expected_cash ?? currentSession.opening_float ?? ''),
      closing_note: '',
      variance_note: '',
      sign_off_name: '',
      sign_off_role: '',
      print_packet: true,
      manual_total: false,
      denominations: {},
    });
  }
  function setQuickCloseDenom(denom, qty) {
    setQuickClose((prev) => {
      const denominations = { ...(prev.denominations || {}), [denom]: qty };
      const total = CASH_DENOMS.reduce((sum, amount) => sum + (amount * num(denominations[amount], 0)), 0);
      return { ...prev, denominations, closing_actual_cash: String(total), manual_total: false };
    });
  }
  async function handleQuickClose() {
    setError(''); setNotice('');
    if (!currentSession?.id) return setError('Select an open session first.');
    if (!browserOnline) return setError('POS is offline. Do not close the drawer until the server connection is back.');
    const variance = num(quickClose.closing_actual_cash) - num(currentSession?.closing_expected_cash);
    if (Math.abs(variance) > 0.009 && !String(quickClose.variance_note || quickClose.closing_note || '').trim()) return setError('Enter a variance or close note before closing with a cash difference.');
    if (!String(quickClose.sign_off_name || '').trim() || !String(quickClose.sign_off_role || '').trim()) return setError('Enter the sign-off name and role before closing the session.');
    try {
      const closed = await closeRegisterSession(currentSession.id, {
        closing_actual_cash: num(quickClose.closing_actual_cash),
        closing_note: quickClose.closing_note || '',
        variance_note: quickClose.variance_note || '',
        sign_off_name: quickClose.sign_off_name || '',
        sign_off_role: quickClose.sign_off_role || '',
        close_mode: 'verified',
        blind_close: false,
        denomination_lines: CASH_DENOMS.map((amount, index) => ({
          line_label: String(amount),
          amount: amount * num(quickClose.denominations?.[amount], 0),
          notes: `qty=${num(quickClose.denominations?.[amount], 0)}`,
          sort_order: index,
        })).filter((line) => line.amount > 0),
      });
      setNotice(`Closed session ${currentSession.session_code}.`);
      setClosedSessionPacket(closed);
      if (quickClose.print_packet) printCloseSessionPacket(closed);
      setQuickClose({ open: false, closing_actual_cash: '', closing_note: '', variance_note: '', sign_off_name: '', sign_off_role: '', print_packet: true, manual_total: false, denominations: {} });
      clearCart();
      await loadAll({ silent: true });
    } catch (e) {
      setError(e.message || 'Failed to close session.');
    }
  }
  function openMoneyDrop() {
    if (!currentSession?.id) return setError('Select an open session first.');
    closeToolsMenu();
    setMoneyDrop({ open: true, amount: '', to_accounting_financial_account_id: '', note: '', reference_no: '' });
  }
  async function handleMoneyDrop() {
    setError(''); setNotice('');
    if (!currentSession?.id) return setError('Select an open session first.');
    if (num(moneyDrop.amount, 0) <= 0) return setError('Money drop amount must be greater than zero.');
    if (!moneyDrop.to_accounting_financial_account_id) return setError('Select the safe or bank destination account for this money drop.');
    try {
      await createCashMovement({
        register_session_id: Number(currentSession.id),
        direction: 'out',
        movement_type: 'safe_drop',
        category: 'Safe Drop',
        amount: num(moneyDrop.amount),
        note: moneyDrop.note || null,
        reference_no: moneyDrop.reference_no || null,
        accounting_financial_account_id: currentSession.register_accounting_financial_account_id || currentRegister?.accounting_financial_account_id || null,
        to_accounting_financial_account_id: Number(moneyDrop.to_accounting_financial_account_id),
        requires_approval: true,
      });
      setNotice(`Money drop recorded: ${money(moneyDrop.amount)}.`);
      setMoneyDrop({ open: false, amount: '', to_accounting_financial_account_id: '', note: '', reference_no: '' });
      await loadAll({ silent: true });
    } catch (e) {
      setError(e.message || 'Failed to record money drop.');
    }
  }
  function openPaidOut() {
    if (!currentSession?.id) return setError('Select an open session first.');
    closeToolsMenu();
    setPaidOut({ open: true, amount: '', category: '', note: '', reference_no: '' });
  }
  async function handlePaidOut() {
    setError(''); setNotice('');
    if (!currentSession?.id) return setError('Select an open session first.');
    if (num(paidOut.amount, 0) <= 0) return setError('Paid out amount must be greater than zero.');
    if (!String(paidOut.category || '').trim()) return setError('Select a paid out category.');
    if (!String(paidOut.reference_no || '').trim()) return setError('Enter the receipt or reference number for this paid out.');
    try {
      await createCashMovement({
        register_session_id: Number(currentSession.id),
        direction: 'out',
        movement_type: 'paid_out',
        category: paidOut.category || 'Expense',
        amount: num(paidOut.amount),
        note: paidOut.note || null,
        reference_no: paidOut.reference_no || null,
        accounting_financial_account_id: currentSession.register_accounting_financial_account_id || currentRegister?.accounting_financial_account_id || null,
      });
      setNotice(`Paid out recorded: ${money(paidOut.amount)}.`);
      setPaidOut({ open: false, amount: '', category: '', note: '', reference_no: '' });
      await loadAll({ silent: true });
    } catch (e) {
      setError(e.message || 'Failed to record paid out.');
    }
  }
  function selectServiceTable(table) {
    setMapEditor((prev) => ({ ...prev, selectedId: table.id }));
    if (mapEditor.editing) return;
    const activeOrder = tableStatus[tableValue(table)] || tableStatus[table.code];
    setTableAction({ open: true, mode: activeOrder ? 'occupied' : 'empty', table, order: activeOrder || null, groupName: activeOrder?.guest_name || '', pax: String(activeOrder?.seat_count || table.seats || ''), targetTable: '' });
  }
  function startServiceContext(area) {
    const type = area === 'Room Service' ? 'room_service' : area === 'Takeout' ? 'takeout' : 'dine_in';
    setTableAction({ open: true, mode: 'context', table: null, order: null, groupName: '', pax: '', targetTable: '', area, type });
  }
  function confirmTableAction() {
    if (tableAction.mode === 'empty') {
      beginOrderContext({ area: tableAction.table?.area || activeArea, label: tableAction.table?.code || '', pax: tableAction.pax, guest: tableAction.groupName, type: 'dine_in' });
    } else if (tableAction.mode === 'context') {
      beginOrderContext({ area: tableAction.area || activeArea, label: tableAction.area || '', pax: tableAction.pax, guest: tableAction.groupName, type: tableAction.type || 'dine_in' });
    }
    setTableAction({ open: false, mode: '', table: null, order: null, groupName: '', pax: '', targetTable: '' });
  }
  function openTableOrder(order) {
    if (!order) return;
    setTableAction((prev) => ({ ...prev, open: false }));
    loadOrderIntoCart(order, true);
  }
  async function stageTransfer(order, targetTable) {
    if (!order || !targetTable) return setError('Choose a target table first.');
    const target = parseTableValue(targetTable);
    setTableAction((prev) => ({ ...prev, open: false }));
    try {
      const transferred = await transferOrderTable(order.id, { target_service_area: target.area || null, target_table_label: target.code });
      loadOrderIntoCart(transferred, false);
      setTerminalScreen('order');
      setNotice(`Order transferred to ${[target.area, target.code].filter(Boolean).join(' · ')}.`);
      await loadAll({ silent: true });
    } catch (e) { setError(e.message || 'Failed to transfer table.'); }
  }
  async function stageMerge(order, targetTable) {
    if (!order || !targetTable) return setError('Choose a table/order to merge with first.');
    const target = parseTableValue(targetTable);
    setTableAction((prev) => ({ ...prev, open: false }));
    try {
      const merged = await mergeOrderTable(order.id, { target_service_area: target.area || null, target_table_label: target.code });
      loadOrderIntoCart(merged, false);
      setTerminalScreen('order');
      setNotice(`Orders merged into ${[target.area, target.code].filter(Boolean).join(' · ')}.`);
      await loadAll({ silent: true });
    } catch (e) { setError(e.message || 'Failed to merge tables.'); }
  }
  function addMapTable() {
    const id = `table-${Date.now()}`;
    const next = {
      id,
      kind: 'table',
      area: ['Room Service', 'Takeout'].includes(activeArea) ? 'Lobby' : activeArea,
      code: `${activeArea.slice(0, 2).toUpperCase()}${areaTables.length + 1}`,
      x: 50,
      y: 50,
      seats: 4,
      shape: activeArea === 'Pool' || activeArea === 'Garden' || activeArea === 'Terrace' ? 'umbrella' : 'round',
    };
    setTableLayout((prev) => ({ ...prev, tables: [...(prev.tables || []), next] }));
    setMapEditor((prev) => ({ ...prev, selectedId: id }));
  }
  function addMapElement(shape = 'rectangle') {
    const id = `element-${Date.now()}`;
    const next = {
      id,
      kind: 'element',
      area: ['Room Service', 'Takeout'].includes(activeArea) ? 'Lobby' : activeArea,
      code: shape === 'label' ? 'Label' : shape[0].toUpperCase() + shape.slice(1),
      x: 50,
      y: 50,
      w: shape === 'line' || shape === 'wall' || shape === 'path' ? 160 : 118,
      h: shape === 'line' || shape === 'wall' ? 14 : (shape === 'label' ? 34 : 68),
      shape,
      fill_color: shape === 'pool' ? '#bae6fd' : shape === 'plant' ? '#bbf7d0' : '#e5e7eb',
    };
    setTableLayout((prev) => ({ ...prev, tables: [...(prev.tables || []), next] }));
    setMapEditor((prev) => ({ ...prev, selectedId: id }));
  }
  function updateMapTable(id, patch) {
    setTableLayout((prev) => ({ ...prev, tables: (prev.tables || []).map((table) => table.id === id ? { ...table, ...patch } : table) }));
  }
  function deleteMapTable(id) {
    setTableLayout((prev) => ({ ...prev, tables: (prev.tables || []).filter((table) => table.id !== id) }));
    setMapEditor((prev) => ({ ...prev, selectedId: prev.selectedId === id ? '' : prev.selectedId }));
  }
  function duplicateSelectedMapItem() {
    if (!selectedMapTable) return;
    const copy = {
      ...selectedMapTable,
      id: `${isMapVisualElement(selectedMapTable) ? 'element' : 'table'}-${Date.now()}`,
      code: `${selectedMapTable.code || 'Item'} Copy`,
      x: Math.min(94, num(selectedMapTable.x, 50) + 4),
      y: Math.min(90, num(selectedMapTable.y, 50) + 4),
    };
    setTableLayout((prev) => ({ ...prev, tables: [...(prev.tables || []), copy] }));
    setMapEditor((prev) => ({ ...prev, selectedId: copy.id }));
  }
  function nudgeSelectedMapItem(dx, dy) {
    if (!selectedMapTable) return;
    updateMapTable(selectedMapTable.id, {
      x: Math.max(6, Math.min(94, num(selectedMapTable.x, 50) + dx)),
      y: Math.max(10, Math.min(90, num(selectedMapTable.y, 50) + dy)),
    });
  }
  function handleMapItemKeyDown(event) {
    const deltas = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    if (deltas[event.key]) {
      event.preventDefault();
      nudgeSelectedMapItem(...deltas[event.key]);
    }
  }
  function updateDraggingTable(event) {
    if (!mapEditor.draggingId) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const x = Math.max(6, Math.min(94, ((event.clientX - rect.left) / rect.width) * 100));
    const y = Math.max(10, Math.min(90, ((event.clientY - rect.top) / rect.height) * 100));
    updateMapTable(mapEditor.draggingId, { x: Math.round(x), y: Math.round(y) });
  }
  async function saveMapLayout() {
    setError(''); setNotice('');
    const seenTables = new Set();
    for (const table of tableLayout.tables || []) {
      if (isMapVisualElement(table)) continue;
      const code = String(table.code || '').trim();
      const area = String(table.area || '').trim();
      if (!code) return setError('Every service table needs a table code before saving the map.');
      const key = `${area.toLowerCase()}::${code.toLowerCase()}`;
      if (seenTables.has(key)) return setError('A table with this code already exists in this area.');
      seenTables.add(key);
    }
    try {
      const saved = await updateTableLayout(tableLayout);
      setTableLayout({
        areas: Array.isArray(saved?.areas) ? saved.areas : tableLayout.areas,
        tables: Array.isArray(saved?.tables) ? saved.tables : tableLayout.tables,
      });
      setMapEditor({ editing: false, selectedId: '', draggingId: '' });
      setMapDraftBaseline(null);
      setMapManagerOpen(false);
      setNotice('Table map saved.');
    } catch (e) {
      setError(e.message || 'Failed to save table map. Manager settings permission may be required.');
    }
  }
  function loadOrderIntoCart(order, shouldResume = true) {
    if (!order) return;
    const after = (nextOrder) => {
      const savedArea = nextOrder.service_area || mapServiceTables.find((table) => table.code === nextOrder.table_label)?.area || activeArea;
      setCurrentOrderId(nextOrder.id); setCurrentOrderNo(nextOrder.order_no || ''); setSessionId(String(nextOrder.register_session_id)); setActiveArea(savedArea || 'Lobby'); setGuestName(nextOrder.guest_name || ''); setTableLabel(nextOrder.table_label || ''); setSeatCount(nextOrder.seat_count || ''); setOrderType(nextOrder.order_type || 'dine_in'); setNote(nextOrder.note || '');
      setCart((nextOrder.lines || []).map((line) => {
        const catalogItem = catalog.find((item) => String(item.id) === String(line.catalog_item_id));
        return recalcLine({ ...savedModifierCartFields(line), local_id: crypto.randomUUID(), catalog_item_id: line.catalog_item_id, name: line.item_name_snapshot, customer_display_name: line.item_name_snapshot, sku_code: line.sku_code, base_price: num(line.unit_price), price: num(line.unit_price), tax_rate: num(catalogItem?.tax_rate), service_charge_rate: num(catalogItem?.service_charge_rate), quantity: num(line.quantity), note: line.note || '', manual_discount_amount: num(line.discount_amount), promo_discount_amount: 0, discount_amount: num(line.discount_amount) });
      }));
      setPayments((nextOrder.payment_breakdown || []).length ? (nextOrder.payment_breakdown || []).map((payment) => ({ tender_type: payment.tender_type, amount_applied: String(payment.amount_applied || ''), amount_received: String(payment.amount_received || payment.amount_applied || ''), reference_no: payment.reference_no || '', accounting_financial_account_id: String(payment.accounting_financial_account_id || ''), room_charge_service_type: payment.room_charge_posting?.service_type || 'room_service', room_charge_booking_date: payment.room_charge_posting?.booking_date || nextOrder.business_date || todayISO(), room_charge_service_date: payment.room_charge_posting?.service_date || nextOrder.business_date || todayISO(), room_charge_room_number: payment.room_charge_posting?.room_number || '', room_charge_guest_label: payment.room_charge_posting?.guest_label || '', room_charge_beds24_booking_id: payment.room_charge_posting?.beds24_booking_id || '', room_charge_order_source: payment.room_charge_posting?.order_source || (nextOrder.order_type === 'room_service' ? 'room_service' : 'restaurant'), room_charge_note: payment.room_charge_posting?.note || '', room_charge_bill_to: payment.room_charge_posting?.bill_to || '', room_charge_booking_snapshot_id: String(payment.room_charge_posting?.booking_snapshot_id || ''), room_charge_picker_query: `${payment.room_charge_posting?.room_number || ''} ${payment.room_charge_posting?.guest_label || ''}`.trim() })) : [emptyPayment(nextOrder.total_amount || '', currentRegister?.accounting_financial_account_id || '')]);
      setTerminalScreen('order'); setNotice(`Loaded ${nextOrder.order_no} into cart.`);
    };
    if (!shouldResume || order.status !== 'held') return after(order);
    resumeOrder(order.id).then(after).catch((e) => setError(e.message || 'Failed to resume held order.'));
  }
  function addQuickAmount(amount) { setPayments((prev) => prev.map((row, idx) => idx === paymentPad.paymentIndex ? { ...row, amount_received: String(amount), amount_applied: row.amount_applied || String(cartTotals.total) } : row)); }
  function setPaymentField(index, key, value) {
    setPayments((prev) => prev.map((row, idx) => idx === index
      ? editCheckoutPaymentField(row, key, value, { singleTender: prev.length === 1, orderTotal: cartTotals.total })
      : row));
  }
  function applyRoomChargeBooking(index, snapshotId) {
    const booking = inHouseBookings.find((row) => String(row.id) === String(snapshotId));
    if (!booking) return;
    setError((current) => current === ROOM_BOOKING_REQUIRED ? '' : current);
    setPayments((prev) => prev.map((row, idx) => idx === index && row.tender_type === 'room_charge'
      ? { ...row, ...roomChargeFieldsForBooking(booking), manual_folio: false }
      : row));
  }
  function clearRoomChargeBooking(index) {
    setPayments((prev) => prev.map((row, idx) => idx === index ? {
      ...row, room_charge_booking_snapshot_id: '', room_charge_room_number: '', room_charge_guest_label: '',
      room_charge_beds24_booking_id: '', room_charge_picker_query: '', manual_folio: false,
      room_charge_booking_date: bookingDate, room_charge_service_date: bookingDate,
      room_charge_bill_to: '', room_charge_note: '',
    } : row));
  }
  function editManualRoomCharge(index, key, value) {
    if (!canManageCheckout) return;
    setPayments((prev) => prev.map((row, idx) => idx === index && !row.room_charge_booking_snapshot_id
      ? { ...row, [key]: value, manual_folio: true }
      : row));
  }
  function applyPayPad(key) {
    setPayments((prev) => prev.map((row, idx) => {
      if (idx !== paymentPad.paymentIndex) return row;
      const target = row.tender_type === 'room_charge' ? 'amount_applied' : paymentPad.target;
      return editCheckoutPaymentField(row, target, applyKeypadInput(row[target], key), { singleTender: prev.length === 1, orderTotal: cartTotals.total });
    }));
  }
  function applyBarcode() {
    const query = barcode.trim().toLowerCase();
    if (!query) return;
    const item = catalog.find((row) => [row.sku_code, row.display_name, row.menu_item_name].some((v) => String(v || '').toLowerCase() === query));
    if (!item) return setError('No matching item found for barcode / code.');
    if (item.is_available === false) return setError(`${item.display_name || item.menu_item_name} is sold out.`);
    openConfiguratorForItem(item); setBarcode('');
  }
  function applySuggestedPromotion(promo) { setCart((prev) => applyPromotion(prev, promo)); setNotice(`Applied ${promo.label}.`); }
  function setManualDiscountForLine(line, nextDiscount) { requestDiscountApproval(nextDiscount, () => { setCart((prev) => prev.map((row) => row.local_id === line.local_id ? updateLineWithDiscount(row, nextDiscount) : row)); setNotice('Line discount updated.'); }); }
  function lineNoteWithTag(note, tag) {
    const clean = String(note || '').trim();
    return clean.includes(tag) ? clean : [clean, tag].filter(Boolean).join(' · ');
  }
  function lineNoteWithoutEligibilityTags(note) {
    return String(note || '').replace(/\s*·?\s*\[(Senior|PWD) 20%[^\]]*\]/g, '').trim();
  }
  function applyEligibilityDiscount(line, label) {
    const unitDiscount = Math.round(num(line.price) * 0.2 * 100) / 100;
    const cap = Math.round(lineGross(line) * 0.2 * 100) / 100;
    const nextDiscount = Math.min(cap, Math.round((num(line.manual_discount_amount) + unitDiscount) * 100) / 100);
    setCart((prev) => prev.map((row) => row.local_id === line.local_id ? updateLineWithDiscount({ ...row, note: lineNoteWithTag(row.note, `[${label} 20%]`) }, nextDiscount) : row));
    setNotice(`${label} 20% applied to one eligible dish.`);
  }
  function clearEligibilityDiscount(line) {
    setCart((prev) => prev.map((row) => row.local_id === line.local_id ? updateLineWithDiscount({ ...row, note: lineNoteWithoutEligibilityTags(row.note) }, 0) : row));
    setNotice('Line discount cleared.');
  }
  function renderOfflineDraftTools() {
    return (
      <div className="offline-draft-tools">
        <button type="button" className="secondary" onClick={() => saveCurrentOfflineDraft('manual-tool-save')} disabled={!cart.length}>
          Save Offline Draft
        </button>
        {!!offlineDrafts.length && (
          <details className="offline-drafts-list">
            <summary>Offline Drafts ({offlineDrafts.length})</summary>
            <div className="offline-drafts-panel">
              {offlineDrafts.slice(0, 6).map((draft) => (
                <div key={draft.id} className="offline-draft-row">
                  <button type="button" className="secondary" onClick={() => restoreOfflineDraft(draft)}>
                    <strong>{draft.table_label || draft.guest_name || 'Offline order'}</strong>
                    <span>{draft.cart?.length || 0} items · {money(draft.totals?.total || 0)} · {draft.saved_at ? new Date(draft.saved_at).toLocaleTimeString() : 'saved locally'}</span>
                  </button>
                  <button type="button" className="secondary" onClick={() => deleteOfflineDraft(draft.id)}>Remove</button>
                </div>
              ))}
            </div>
          </details>
        )}
      </div>
    );
  }

  if (authRecoveryRequired) {
    function saveAndSignIn() {
      const reason = paymentConfirmationUnknown.current || currentOrderId ? 'payment-connection-failed' : 'session-ended';
      if (cart.length && !saveCurrentOfflineDraft(reason)) return;
      window.location.replace('/login?next=%2Fpos');
    }
    return <section className="section auth-status-card">
      <h1>Sign in again to continue</h1>
      <p className="muted">Your POS session ended. No payment or order can be posted until you sign in again.</p>
      {cart.length > 0 && <p>Your current cart will be saved locally so you can review it after signing in. Check Orders before taking or repeating payment.</p>}
      {error && <p className="error-text" role="alert">{error}</p>}
      <button className="primary" type="button" disabled={paymentSubmitting} onClick={saveAndSignIn}>{paymentSubmitting ? 'Checking payment…' : cart.length ? 'Save local draft & sign in' : 'Sign in'}</button>
    </section>;
  }

  return (
    <div className="stack pos-page-root">
      <h1 className="sr-only">Point of Sale</h1>
      {terminalScreen !== 'order' && (
      <section className="section pos-terminal-top">
        <div className="pos-compact-topbar">
          <div className="pos-brand-mini">
            <strong className="pos-terminal-brand"><span aria-hidden="true">HO</span> POS</strong>
            <span>{terminalScreen === 'spaces' ? 'Spaces' : 'Order'}</span>
          </div>
          <label className="pos-session-compact">
            <span>Session</span>
            <select value={sessionId} onChange={(e) => setSessionId(e.target.value)}>
              <option value="">Select session</option>
              {sessions.map((row) => (
                <option key={row.id} value={row.id}>{row.session_code} · {row.register_name}</option>
              ))}
            </select>
          </label>
          <div className="pos-status-cluster" aria-label="Terminal status">
            <span className={`badge ${currentSessionIsStale ? 'danger' : currentSession ? 'success' : 'warn'}`}>
              {currentSessionIsStale ? 'Stale session' : currentSession ? currentSession.session_code : 'No session'}
            </span>
            {currentOrderId && (
              <span className="badge info">Editing {currentOrderNo || `Order #${currentOrderId}`}</span>
            )}
            <span className={`badge ${browserOnline ? 'success' : 'warn'}`}>
              {browserOnline ? 'Online' : 'Offline draft mode'}
            </span>
            <span className={`badge ${terminalHealthSummary.tone}`}>{terminalHealthSummary.label}</span>
            {!!offlineDrafts.length && <span className="badge warn">{offlineDrafts.length} local drafts</span>}
          </div>
          <div className="pos-top-message">
            {!!error && <span className="error-text">{error}</span>}
            {!error && !!notice && <span className="notice-text">{notice}</span>}
            {!error && !notice && terminalHealthSummary.tone !== 'success' && <span className="notice-text">{terminalHealthSummary.detail}</span>}
          </div>
          <div className="pos-top-actions">
            <details className="pos-tools-menu" ref={toolsMenuRef}>
              <summary>Tools</summary>
              <div className="pos-tools-panel">
                {currentSession && <div className="pos-tools-group-label">Shift and cash</div>}
                {currentSession && (
                  <button type="button" className="secondary" onClick={openMoneyDrop}>Money Drop</button>
                )}
                {currentSession && (
                  <button type="button" className="secondary" onClick={openPaidOut}>Paid Out / Expense</button>
                )}
                {currentSession && (
                  <button type="button" className="secondary" onClick={openQuickClose}>Close Session</button>
                )}
                <div className="pos-tools-group-label">Menu and layout</div>
                <button type="button" className="secondary" onClick={() => { closeToolsMenu(); setAvailabilityOpen(true); }}>Menu Availability</button>
                <button type="button" className="secondary" onClick={openMapManager}>Manage Service Map</button>
                <div className="pos-tools-group-label">Display and utility</div>
                <button type="button" className="secondary" onClick={openCustomerDisplay}>Open Customer Screen</button>
                <button type="button" className="secondary" onClick={() => { closeToolsMenu(); requestFullScreen(); }}>Full Screen</button>
                {renderOfflineDraftTools()}
                {!!lastReceipt && (
                  <button type="button" className="secondary" onClick={() => printReceipt({ ...lastReceipt, receipt_profile: receiptProfile })}>Reprint Last Receipt</button>
                )}
              </div>
            </details>
            {user?.role === 'kitchen_barista' && canAccess(user, 'kitchen.view') &&
              Array.isArray(user.ticket_stations) && user.ticket_stations.includes('kitchen') && (
              <Link href="/kitchen?station=kitchen" target="_blank" rel="noopener noreferrer" className="terminal-exit-link"
                aria-label="Kitchen tickets (opens in a new tab)">Kitchen tickets ↗</Link>
            )}
            {canAccess(user, 'kitchen.view') && (!Array.isArray(user?.kds_station_scope) || user.kds_station_scope.includes('cafe')) && (['cafe', 'barista'].includes(user?.role) ||
              (user?.role === 'kitchen_barista' && Array.isArray(user.ticket_stations) && user.ticket_stations.includes('cafe'))) && (
              <Link href="/kitchen?station=cafe" target="_blank" rel="noopener noreferrer" className="terminal-exit-link"
                aria-label="Café tickets (opens in a new tab)">Café tickets ↗</Link>
            )}
            <Link href="/dashboard" className="terminal-exit-link">Exit POS</Link>
          </div>
        </div>
      </section>
      )}
      {!browserOnline && <section className="section offline-pos-warning"><div className="offline-warning-grid"><div><strong>{terminalHealthSummary.label}</strong><p className="small muted">{terminalHealthSummary.detail}</p><p className="small muted">{terminalHealthSummary.action}</p></div>{renderOfflineDraftTools()}</div></section>}
      {sessionsStatus === 'loading' && <section className="section pos-session-state" aria-live="polite" aria-busy="true"><h2>Loading register sessions…</h2><p className="muted">Checking the current drawer and shift before opening the terminal.</p></section>}
      {sessionsStatus === 'error' && !sessions.length && <section className="section pos-session-state" role="alert"><h2>Could not load register sessions</h2><p className="muted">The terminal will not offer a new session until it confirms the current drawer state.</p><button type="button" className="primary" onClick={() => loadAll()}>Retry</button></section>}
      {sessionsStatus === 'loaded' && !sessions.length && <section className="section"><h2>Open a Session</h2><form className="form-grid" onSubmit={handleOpenSession} style={{ marginTop: 12 }}><label className="field">Register<select value={openSessionForm.register_id} onChange={(e) => setOpenSessionForm((prev) => ({ ...prev, register_id: e.target.value }))}><option value="">Select register</option>{registers.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label><label className="field">Business Date<input type="date" value={openSessionForm.business_date} onChange={(e) => setOpenSessionForm((prev) => ({ ...prev, business_date: e.target.value }))} /></label><label className="field">Shift Name<input value={openSessionForm.shift_name} onChange={(e) => setOpenSessionForm((prev) => ({ ...prev, shift_name: e.target.value }))} /></label><label className="field">Opening Float<input type="number" step="0.01" value={openSessionForm.opening_float} onChange={(e) => setOpenSessionForm((prev) => ({ ...prev, opening_float: e.target.value }))} /></label><label className="field" style={{ gridColumn: '1 / -1' }}>Note<textarea value={openSessionForm.opening_note} onChange={(e) => setOpenSessionForm((prev) => ({ ...prev, opening_note: e.target.value }))} /></label><div className="row"><button className="primary" type="submit">Open Session</button></div></form></section>}
      {currentSessionIsStale && <section className="stale-session-interlock" role="alert"><div><span className="eyebrow">Shift action required</span><h2>This register is still on {currentSession.business_date}</h2><p>Today is {todayISO()}. Close and reconcile this session before taking another order so sales, receipts, and reports use the correct business date.</p></div><div className="row wrap"><button type="button" className="primary" onClick={openQuickClose}>Count and close session</button><Link href="/sessions" className="secondary-link">Review session history</Link></div></section>}
      {sessions.length > 0 && !currentSessionIsStale && terminalScreen === 'spaces' && (
        <section className="pos-redesign pos-spaces-screen">
          <div className="spaces-command-strip">
            <label className="spaces-area-picker">Service area<select aria-label="Service area" value={activeArea} onChange={(event) => setActiveArea(event.target.value)}>{serviceAreas.map((area) => <option key={area} value={area}>{area}</option>)}</select></label>
            <div className="spaces-area-tabs" role="group" aria-label="Service areas">{serviceAreas.map((area) => <button key={area} type="button" aria-pressed={activeArea === area} className={activeArea === area ? 'active' : ''} onClick={() => setActiveArea(area)}>{area}</button>)}</div>
            <button type="button" className="primary start-order-first-button" onClick={beginUnassignedDineInOrder}>Start Order First</button>
          </div>
          <div className="spaces-grid">
            <div className="spaces-map-panel">
              <div className="spaces-panel-head"><div><h2>{activeArea}</h2><p className="muted">Select a table to start or continue an order.</p></div></div>
              {['Room Service', 'Takeout'].includes(activeArea) ? (
                <div className="service-context-card">
                  <button type="button" className="service-context-main" onClick={() => startServiceContext(activeArea)}>{activeArea}</button>
                  <p className="muted">{activeArea === 'Room Service' ? 'Create a room-service order, then use room charge in payment when needed.' : 'Create a counter/pickup order without a physical table.'}</p>
                  {activeArea === 'Room Service' && (
                    <div className="row wrap" style={{ marginTop: 12 }}>
                      {inHouseBookings.map((booking) => (
                        <button key={booking.id} type="button" className="secondary" onClick={() => chooseRoomServiceBooking(booking)}>
                          {booking.room_number} · {booking.guest_label || booking.guest_name || 'Guest'}
                        </button>
                      ))}
                      {!inHouseBookings.length && <span className="small muted">No connected in-house bookings for this business date.</span>}
                    </div>
                  )}
                </div>
              ) : (
                <div className={`hotel-map-surface resort-map area-${activeArea.toLowerCase().replace(/\s+/g, '-')}`}>
                  {areaMapElements.map((element) => <div key={element.id || element.code} className={`map-visual-node ${element.shape || 'rectangle'}`} style={{ '--x': `${element.x}%`, '--y': `${element.y}%`, '--w': `${num(element.w, 118)}px`, '--h': `${num(element.h, 68)}px`, '--fill': element.fill_color || '#e5e7eb' }}><span>{element.code}</span></div>)}
                  {areaTables.map((table) => {
                    const activeOrder = tableStatus[tableValue(table)] || tableStatus[table.code];
                    return <button key={table.id || table.code} type="button" className={`hotel-table-node ${table.shape} ${activeOrder ? 'occupied' : ''} ${mapEditor.selectedId === table.id ? 'active' : ''}`} style={{ '--x': `${table.x}%`, '--y': `${table.y}%` }} onPointerDown={(e) => { if (!mapEditor.editing) return; e.preventDefault(); e.currentTarget.setPointerCapture?.(e.pointerId); setMapEditor((prev) => ({ ...prev, selectedId: table.id, draggingId: table.id })); }} onClick={() => selectServiceTable(table)}><span>{table.shape === 'umbrella' ? '☂ ' : ''}{table.code}</span><small>{activeOrder ? activeOrder.status : `${table.seats} pax`}</small></button>;
                  })}
                </div>
              )}
            </div>
            <aside className="spaces-queue-panel">
              <div className="spaces-panel-head"><div><h2>Service Queue</h2><p className="muted">Orders and available tables.</p></div><button type="button" className="secondary" onClick={() => loadAll({ silent: true })}>Refresh</button></div>
              <div className="queue-tabs compact">{PRIMARY_QUEUE_VIEWS.map((view) => <button key={view} type="button" className={serviceQueueView === view ? 'active' : ''} onClick={() => setServiceQueueView(view)}>{QUEUE_VIEW_LABELS[view]}</button>)}<label className="queue-view-select"><span>View</span><select value={SECONDARY_QUEUE_VIEWS.includes(serviceQueueView) ? serviceQueueView : ''} onChange={(e) => e.target.value ? setServiceQueueView(e.target.value) : null}><option value="">More</option>{SECONDARY_QUEUE_VIEWS.map((view) => <option key={view} value={view}>{QUEUE_VIEW_LABELS[view]}</option>)}</select></label></div>
              <div className="queue-list">{serviceQueueItems.map((row) => <button key={`${row.kind}-${row.order?.id || row.table?.id || row.name}`} type="button" className={`queue-row priority-${row.urgency || 'normal'} ${row.kind === 'table' && row.status === 'empty' ? 'empty' : ''}`} onClick={() => row.order ? loadOrderIntoCart(row.order, true) : selectServiceTable(row.table)}><div><strong>{row.name}{row.guest ? ` · ${row.guest}` : ''}{row.pax ? ` · ${row.pax} pax` : ''}</strong><div className="small muted">{row.area} · {elapsedLabel(row.ageMinutes)} · {row.statusLabel || serviceLabel(row.status)}</div></div><div className="text-right"><span className={`badge ${row.status === 'empty' ? 'info' : row.status === 'held' ? 'warn' : row.unpaid ? 'warn' : 'success'}`}>{row.statusLabel || serviceLabel(row.status)}</span><div className="small muted">{row.unpaid ? `${money(row.unpaid)} unpaid` : row.kind === 'table' ? 'Ready' : ''}</div></div></button>)}{!serviceQueueItems.length && <p className="muted">No matching service items.</p>}</div>
            </aside>
          </div>
        </section>
      )}
      {sessions.length > 0 && !currentSessionIsStale && terminalScreen === 'order' && (
        <section className="pos-redesign order-terminal-screen cashier-workspace">
          <header className="order-topbar">
            <div className="order-nav-block">
              <button type="button" className="secondary" onClick={returnToSpaces}>‹ Spaces</button>
            </div>
            <div className="order-context">
              <span className="cashier-context-label">{ORDER_TYPE_LABELS[orderType] || orderType}{currentOrderNo ? ` · ${currentOrderNo}` : ''}</span>
              <h2>{tableLabel || (needsTableAssignment ? 'New dine-in order' : 'New order')}</h2>
            </div>
            <div className="order-primary-actions">
              <details className="pos-tools-menu order-more-menu">
                <summary>Order tools</summary>
                <div className="pos-tools-panel">
                  <button type="button" className="secondary" onClick={() => currentOrderId ? setTableAction({ open: true, mode: 'occupied', table: { area: activeArea, code: tableLabel }, order: { id: currentOrderId, guest_name: guestName, seat_count: seatCount }, groupName: '', pax: seatCount, targetTable: '' }) : setNotice('Save or hold the order once before transferring it.')}>Transfer Order</button>
                  <button type="button" className="secondary" onClick={openAssignTablePrompt}>Assign / Change Table</button>
                  <button type="button" className="secondary" onClick={() => setNotice('Choose the target order from Spaces, then use Merge from its action sheet.')}>Merge Orders</button>
                  <button type="button" className="secondary" onClick={clearCart}>Clear Order</button>
                  <button type="button" className="secondary" onClick={() => setAvailabilityOpen(true)}>Menu Availability</button>
                  <button type="button" className="secondary" onClick={openCustomerDisplay}>Open Customer Screen</button>
                  <button type="button" className="secondary" onClick={requestFullScreen}>Full Screen</button>
                  {renderOfflineDraftTools()}
                  <button type="button" className="secondary" onClick={exitTerminal}>Exit POS</button>
                </div>
              </details>
            </div>
            <div className="cashier-terminal-state cashier-context-strip" role="group" aria-label="Terminal status">
              <span className="cashier-session-context">
                <strong>{currentSession?.register_name || 'Register'}</strong>
                <span>{currentSession?.session_code || 'No session'}</span>
              </span>
              <span className={`badge ${browserOnline ? 'success' : 'warn'}`}>{browserOnline ? 'Online' : 'Offline draft mode'}</span>
              {browserOnline && <span className={`badge ${terminalHealthSummary.tone}`}>{terminalHealthSummary.label}</span>}
              {!!offlineDrafts.length && <span className="badge warn">{offlineDrafts.length} local drafts</span>}
            </div>
          </header>
          {error && !paymentOpen ? <div className="cashier-feedback cashier-error" role="alert">{error}</div> : null}
          {!error && notice ? <div className="cashier-feedback cashier-notice" role="status">{notice}</div> : null}
          {!error && !notice && browserOnline && terminalHealthSummary.tone !== 'success' && <div className="cashier-feedback cashier-warning" role="status">
            <strong>{terminalHealthSummary.label}.</strong> {terminalHealthSummary.detail}
          </div>}
          <div className="order-workspace" data-order-pane={orderPane}>
            <section id="order-menu-panel" ref={menuPanelRef} className="order-items-panel" role="region" aria-label="Menu items" tabIndex={0}>
              <div className="cashier-panel-heading"><h3>Menu</h3></div>
              <div className="order-search-row"><label className="field">Search<input ref={searchRef} placeholder="Search menu" value={search} onChange={(e) => setSearch(e.target.value)} /></label><label className="field pos-code-field">Code<input ref={barcodeRef} value={barcode} onChange={(e) => setBarcode(e.target.value)} onKeyDown={(e) => e.key === 'Enter' ? applyBarcode() : null} placeholder="Scan" /></label><button type="button" className="secondary" onClick={applyBarcode}>Add by code</button></div>
            <nav className="order-category-rail" aria-label="Menu categories">{categories.map((category) => <button key={category} type="button" className={selectedCategory === category ? 'active' : ''} aria-pressed={selectedCategory === category} onClick={() => setSelectedCategory(category)}>{category}</button>)}</nav>
              <div className="order-item-grid">{productGroups.map((group, index) => <button key={group.key} type="button" className={`order-item-card ${index < 6 && search ? 'search-priority-card' : ''} ${group.photo_url ? 'has-photo' : 'no-photo'} ${!group.is_available ? 'sold-out' : ''}`} disabled={!group.is_available} onClick={() => chooseProductGroup(group)}>{!group.is_available && <span className="sold-out-ribbon">Sold Out</span>}{!group.representative?.external_sku_id && <span className="local-only-ribbon">Local only</span>}{group.photo_url ? <img src={group.photo_url} alt="" loading="lazy" onError={(event) => { event.currentTarget.remove(); }} /> : <span className={`item-photo-fallback menu-art-${menuIcon(group.representative?.category_name)}`}><PosIcon name={menuIcon(group.representative?.category_name)} /></span>}<span className="item-card-body"><strong>{group.label}</strong><span className="item-card-meta"><b>{groupPriceLabel(group)}</b>{!group.is_available ? 'Sold out' : group.availableItems.length > 1 ? `${group.availableItems.length} choices` : group.has_options ? 'Customize' : <span aria-hidden="true" className="cashier-item-plus">+</span>}</span></span></button>)}
                {!productGroups.length && (search.trim() && catalog.length ? (
                  <div className="card row wrap" style={{ gridColumn: '1 / -1' }}>
                    <span role="status">{selectedCategory === 'All' ? 'No menu items match your search.' : `No matches in ${selectedCategory}.`}</span>
                    {selectedCategory !== 'All' && (
                      <button type="button" className="secondary" onClick={() => { setSelectedCategory('All'); searchRef.current?.focus(); }}>Search all categories</button>
                    )}
                    <button type="button" className="secondary" onClick={() => { setSearch(''); searchRef.current?.focus(); }}>Clear search</button>
                  </div>
                ) : <div className="card muted">No active items in this category.</div>)}
              </div>
            </section>
            <aside id="order-cart-panel" className="order-cart-panel" aria-labelledby="order-cart-title">
              <div className="order-cart-heading"><div className="cashier-panel-heading"><h2 id="order-cart-title" ref={cartHeadingRef} tabIndex={-1}>Current order</h2></div><span className="cashier-item-count">{orderItemCount} {orderItemCount === 1 ? 'item' : 'items'}</span></div>
              <div className={`cart-context-box ${needsTableAssignment ? 'needs-table' : ''}`}><strong>{tableLabel || (needsTableAssignment ? 'No table assigned' : ORDER_TYPE_LABELS[orderType]) || 'Order'}</strong><span>{needsTableAssignment ? 'Assign a table before holding or saving. Paying now does not require one.' : (guestName || 'Walk-in')}{!needsTableAssignment && seatCount ? ` · ${seatCount} pax` : ''}</span></div>
              <div className="cart-lines-box" tabIndex={0} aria-label="Cart items">{cart.map((line) => <button key={line.local_id} type="button" className="calm-cart-line" onClick={() => openConfiguratorForLine(line)}><div><div className="cart-line-main"><span className="cart-line-qty">{num(line.quantity)}x</span><strong>{line.name}</strong></div>{lineDetailParts(line).map((part) => <span key={part} className="cart-line-detail">{part}</span>)}{num(line.discount_amount) > 0 && <span className="cart-line-detail discount">Less {money(line.discount_amount)}</span>}</div><strong className="cart-line-total">{money(Math.max(lineGross(line) - num(line.discount_amount), 0))}</strong></button>)}{!cart.length && <div className="cashier-empty-order"><strong>No items yet</strong><p>Select a dish or drink from the menu to start.</p></div>}</div>
              <div className="cart-total-box">
                <details className="cashier-order-note"><summary>{note ? 'Edit order note' : 'Add order note'}</summary><label className="field">Order note<textarea rows="2" value={note} onChange={(e) => setNote(e.target.value)} /></label></details>
                {!!cart.length && (cartTotals.discount > 0 || cartTotals.tax > 0 || cartTotals.serviceCharge > 0) && <div className="cashier-order-breakdown">
                  <div className="pos-summary-row"><span>Subtotal</span><strong>{money(cartTotals.subtotal)}</strong></div>
                  {cartTotals.discount > 0 && <div className="pos-summary-row"><span>Discount</span><strong>{money(cartTotals.discount)}</strong></div>}
                  {cartTotals.tax > 0 && <div className="pos-summary-row"><span>Tax</span><strong>{money(cartTotals.tax)}</strong></div>}
                  {cartTotals.serviceCharge > 0 && <div className="pos-summary-row"><span>Service charge</span><strong>{money(cartTotals.serviceCharge)}</strong></div>}
                </div>}
                <div className="pos-summary-row pos-summary-total"><span>Order total</span><strong>{money(cartTotals.total)}</strong></div>
                <button type="button" className="primary pos-pay-button" onClick={openPaymentTerminal} disabled={!cart.length}>Pay {money(cartTotals.total)} <span aria-hidden="true">→</span></button>
                <div className="cashier-secondary-actions">
                  {needsTableAssignment && <button type="button" className="secondary order-cart-assign" onClick={openAssignTablePrompt}>Assign table</button>}
                  <button type="button" className="secondary" disabled={!cart.length} onClick={() => handleSaveDraft('held')}>Hold order</button>
                </div>
              </div>
            </aside>
          </div>
          <nav className="order-pane-switch" aria-label="Order view">
            {orderPane === 'cart' ? (
              <button type="button" className="cashier-return-menu" aria-controls="order-menu-panel" onClick={() => showOrderPane('menu')}>‹ Back to menu</button>
            ) : (
              <button type="button" className="cashier-review-order" aria-controls="order-cart-panel" onClick={() => showOrderPane('cart')}><span>Review order <small>{orderItemCount} {orderItemCount === 1 ? 'item' : 'items'}</small></span><strong>{money(cartTotals.total)} <span aria-hidden="true">→</span></strong></button>
            )}
          </nav>
        </section>
      )}
      {assignTablePrompt.open && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Assign table" tabIndex={-1}><div className="modal-card modal-card-medium assign-table-modal"><div className="modal-header"><div><h2>Assign Table</h2><p className="muted">This dine-in order can be built first. Pay now if the guest is still here, or assign a table before holding, saving, or leaving it active.</p></div><button type="button" className="secondary" onClick={closeAssignTablePrompt}>Cancel</button></div><div className="modal-form stack-tight"><label className="field">Available Table<select value={assignTablePrompt.targetTable} onChange={(e) => setAssignTablePrompt((prev) => ({ ...prev, targetTable: e.target.value }))}><option value="">Choose table</option>{availableAssignmentTables.map((table) => <option key={table.id || tableValue(table)} value={tableValue(table)}>{table.area} · {table.code}{table.seats ? ` · ${table.seats} pax` : ''}</option>)}</select></label>{!availableAssignmentTables.length && <p className="error-text small">No available tables are configured. Add or free a table from Spaces first.</p>}<div className="pax-picker"><span className="small muted">Pax</span>{PAX_PRESETS.map((pax) => <button key={pax} type="button" className={String(assignTablePrompt.pax) === String(pax) ? 'active' : ''} onClick={() => setAssignTablePrompt((prev) => ({ ...prev, pax: String(pax) }))}>{pax}</button>)}</div><div className="form-grid"><label className="field">Guest Count<input type="number" min="0" value={assignTablePrompt.pax} onChange={(e) => setAssignTablePrompt((prev) => ({ ...prev, pax: e.target.value }))} /></label><label className="field">Group / Guest Name<input value={assignTablePrompt.groupName} onChange={(e) => setAssignTablePrompt((prev) => ({ ...prev, groupName: e.target.value }))} placeholder="Optional" /></label></div><div className="row wrap"><button type="button" className="primary" onClick={assignSelectedTable} disabled={!assignTablePrompt.targetTable}>Assign Table</button><button type="button" className="secondary" onClick={closeAssignTablePrompt}>Keep Ordering</button></div></div></div></div>}
      {availabilityOpen && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Menu availability" tabIndex={-1}><div className="modal-card modal-card-medium availability-modal"><div className="modal-header"><div><h2>Menu Availability</h2><p className="muted">Manager tool for sold-out items and variations.</p></div><button type="button" className="secondary" onClick={() => setAvailabilityOpen(false)}>Close</button></div><div className="modal-form stack-tight"><label className="field">Search menu<input value={availabilitySearch} onChange={(e) => setAvailabilitySearch(e.target.value)} placeholder="Item, category, or variation" /></label><div className="availability-list">{availabilityRows.map((item) => <div key={item.id} className={`availability-row ${item.is_available === false ? 'sold-out' : ''}`}><div><strong>{item.display_name || item.menu_item_name}</strong><div className="small muted">{item.category_name || 'Uncategorized'}{item.variant_name ? ` · ${item.variant_name}` : ''}</div></div><span className={`badge ${item.is_available === false ? 'warn' : 'success'}`}>{item.is_available === false ? 'Sold out' : 'Available'}</span><button type="button" className="secondary" onClick={() => setItemAvailability(item, item.is_available === false)}>{item.is_available === false ? 'Restore' : 'Mark sold out'}</button></div>)}{!availabilityRows.length && <p className="muted">No matching items.</p>}</div></div></div></div>}
      {mapManagerOpen && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Service area map" tabIndex={-1}><div className="modal-card modal-card-wide map-manager-modal"><div className="modal-header"><div><span className="eyebrow">Layout editor</span><h2>Service Area Map</h2><p className="muted">Drag tables into place, select one to edit it, then save or discard the draft.</p></div><button type="button" className="secondary" onClick={discardMapLayout}>Discard & Close</button></div><div className="modal-form map-manager-body"><div className="spaces-area-tabs">{serviceAreas.filter((area) => !['Room Service', 'Takeout'].includes(area)).map((area) => <button key={area} type="button" className={activeArea === area ? 'active' : ''} onClick={() => setActiveArea(area)}>{area}</button>)}</div><div className={`hotel-map-surface map-manager-surface editing area-${activeArea.toLowerCase().replace(/\s+/g, '-')}`} onPointerMove={updateDraggingTable} onPointerUp={() => setMapEditor((prev) => ({ ...prev, draggingId: '' }))} onPointerLeave={() => setMapEditor((prev) => ({ ...prev, draggingId: '' }))}>{areaMapElements.map((element) => <button key={element.id || element.code} type="button" className={`map-visual-node editable ${element.shape || 'rectangle'} ${mapEditor.selectedId === element.id ? 'active' : ''}`} style={{ '--x': `${element.x}%`, '--y': `${element.y}%`, '--w': `${num(element.w, 118)}px`, '--h': `${num(element.h, 68)}px`, '--fill': element.fill_color || '#e5e7eb' }} onPointerDown={(e) => { e.preventDefault(); e.currentTarget.setPointerCapture?.(e.pointerId); setMapEditor((prev) => ({ ...prev, selectedId: element.id, draggingId: element.id })); }} onClick={() => setMapEditor((prev) => ({ ...prev, selectedId: element.id }))} onKeyDown={handleMapItemKeyDown}><span>{element.code}</span></button>)}{areaTables.map((table) => <button key={table.id || table.code} type="button" className={`hotel-table-node ${table.shape} ${mapEditor.selectedId === table.id ? 'active' : ''}`} style={{ '--x': `${table.x}%`, '--y': `${table.y}%` }} onPointerDown={(e) => { e.preventDefault(); e.currentTarget.setPointerCapture?.(e.pointerId); setMapEditor((prev) => ({ ...prev, selectedId: table.id, draggingId: table.id })); }} onClick={() => setMapEditor((prev) => ({ ...prev, selectedId: table.id }))} onKeyDown={handleMapItemKeyDown}><span>{table.shape === 'umbrella' ? '☂ ' : ''}{table.code}</span><small>{table.seats} pax</small></button>)}</div><div className="hotel-map-editor map-manager-fields"><div className="row wrap map-add-row"><button type="button" className="secondary" onClick={addMapTable}>Add Table</button><button type="button" className="secondary" onClick={duplicateSelectedMapItem} disabled={!selectedMapTable}>Duplicate</button><button type="button" className="secondary" onClick={() => selectedMapTable && updateMapTable(selectedMapTable.id, { x: Math.round(num(selectedMapTable.x, 50) / 5) * 5, y: Math.round(num(selectedMapTable.y, 50) / 5) * 5 })} disabled={!selectedMapTable}>Snap to Grid</button>{MAP_ELEMENT_SHAPES.slice(0, 6).map((shape) => <button key={shape} type="button" className="secondary" onClick={() => addMapElement(shape)}>Add {shape}</button>)}<button type="button" className="primary" onClick={saveMapLayout}>Save Map</button></div>{selectedMapTable ? <div className="hotel-map-editor-fields map-detail-fields"><label className="field">Name / Label<input value={selectedMapTable.code || ''} onChange={(e) => updateMapTable(selectedMapTable.id, { code: e.target.value })} /></label><label className="field">Area<select value={selectedMapTable.area || activeArea} onChange={(e) => updateMapTable(selectedMapTable.id, { area: e.target.value })}>{serviceAreas.filter((area) => !['Room Service', 'Takeout'].includes(area)).map((area) => <option key={area} value={area}>{area}</option>)}</select></label><label className="field">Kind<select value={isMapVisualElement(selectedMapTable) ? 'element' : 'table'} onChange={(e) => updateMapTable(selectedMapTable.id, e.target.value === 'element' ? { kind: 'element', seats: 0, w: selectedMapTable.w || 118, h: selectedMapTable.h || 68, fill_color: selectedMapTable.fill_color || '#e5e7eb' } : { kind: 'table', seats: selectedMapTable.seats || 4 })}><option value="table">Service table</option><option value="element">Visual element</option></select></label>{isMapVisualElement(selectedMapTable) ? <><label className="field">Shape<select value={selectedMapTable.shape || 'rectangle'} onChange={(e) => updateMapTable(selectedMapTable.id, { shape: e.target.value })}>{MAP_ELEMENT_SHAPES.map((shape) => <option key={shape} value={shape}>{shape}</option>)}</select></label><label className="field">Fill<input type="color" value={selectedMapTable.fill_color || '#e5e7eb'} onChange={(e) => updateMapTable(selectedMapTable.id, { fill_color: e.target.value })} /></label><label className="field">Width<input type="number" min="24" value={selectedMapTable.w || 118} onChange={(e) => updateMapTable(selectedMapTable.id, { w: num(e.target.value, 118) })} /></label><label className="field">Height<input type="number" min="8" value={selectedMapTable.h || 68} onChange={(e) => updateMapTable(selectedMapTable.id, { h: num(e.target.value, 68) })} /></label><div className="map-color-swatches">{MAP_ELEMENT_COLORS.map((color) => <button key={color} type="button" style={{ '--swatch': color }} className={selectedMapTable.fill_color === color ? 'active' : ''} onClick={() => updateMapTable(selectedMapTable.id, { fill_color: color })} />)}</div></> : <><label className="field">Seats<input type="number" min="1" value={selectedMapTable.seats || 1} onChange={(e) => updateMapTable(selectedMapTable.id, { seats: num(e.target.value, 1) })} /></label><label className="field">Shape<select value={selectedMapTable.shape || 'round'} onChange={(e) => updateMapTable(selectedMapTable.id, { shape: e.target.value })}>{TABLE_SHAPES.map((shape) => <option key={shape} value={shape}>{shape}</option>)}</select></label></>}<button type="button" className="danger" onClick={() => deleteMapTable(selectedMapTable.id)}>Delete selected</button><span className="small muted">Tip: use arrow keys to nudge the selected item.</span></div> : <p className="small muted">Tap an element on the map to edit it.</p>}</div></div></div></div>}
      {tableAction.open && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Table action" tabIndex={-1}><div className="modal-card modal-card-medium table-action-modal"><div className="modal-header"><div><h2>{tableAction.mode === 'occupied' ? [tableAction.table?.area, tableAction.table?.code].filter(Boolean).join(' · ') : tableAction.area || tableAction.table?.code || 'Service Context'}</h2><p className="muted">{tableAction.mode === 'occupied' ? 'This table has an active order.' : 'Start a new group quickly.'}</p></div><button type="button" className="secondary" onClick={() => setTableAction({ open: false, mode: '', table: null, order: null, groupName: '', pax: '', targetTable: '' })}>Cancel</button></div>{tableAction.mode === 'occupied' ? <div className="modal-form stack-tight"><button type="button" className="primary table-open-primary" onClick={() => openTableOrder(tableAction.order)}>Open Order</button><div className="transfer-box"><label className="field">Table tools<select value={tableAction.targetTable} onChange={(e) => setTableAction((prev) => ({ ...prev, targetTable: e.target.value }))}><option value="">Choose table</option>{(tableLayout.tables || []).filter((table) => !isMapVisualElement(table) && tableValue(table) !== tableValue(tableAction.table)).map((table) => <option key={table.id || tableValue(table)} value={tableValue(table)}>{table.area} · {table.code}</option>)}</select></label><p className="small muted">Transfer moves this order to an empty table. Merge combines it into the active order at the target table.</p><div className="row wrap"><button type="button" className="secondary" onClick={() => stageTransfer(tableAction.order, tableAction.targetTable)}>Transfer Order</button><button type="button" className="secondary" onClick={() => stageMerge(tableAction.order, tableAction.targetTable)}>Merge Orders</button></div></div></div> : <div className="modal-form stack-tight"><div className="pax-picker"><span className="small muted">Pax</span>{PAX_PRESETS.map((pax) => <button key={pax} type="button" className={String(tableAction.pax) === String(pax) ? 'active' : ''} onClick={() => setTableAction((prev) => ({ ...prev, pax: String(pax) }))}>{pax}</button>)}</div><div className="form-grid"><label className="field">Guest Count<input type="number" min="0" value={tableAction.pax} onChange={(e) => setTableAction((prev) => ({ ...prev, pax: e.target.value }))} /></label><label className="field">Group / Guest Name<input value={tableAction.groupName} onChange={(e) => setTableAction((prev) => ({ ...prev, groupName: e.target.value }))} placeholder="Optional" /></label></div><div className="row wrap"><button type="button" className="primary" onClick={confirmTableAction}>Continue to Order</button><button type="button" className="secondary" onClick={() => setTableAction({ open: false, mode: '', table: null, order: null, groupName: '', pax: '', targetTable: '' })}>Cancel</button></div></div>}</div></div>}
      {lineEditor.open && selectedLine && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Edit order line" tabIndex={-1}><div className="modal-card"><div className="modal-header"><div><h2>{selectedLine.name}</h2><p className="muted">{selectedLine.note || 'Cart line'}</p></div><button type="button" className="secondary" onClick={() => setLineEditor({ open: false, lineId: '' })}>Close</button></div><div className="modal-form stack-tight"><div className="quantity-picker"><button type="button" onClick={() => updateQty(selectedLine.local_id, -1)}>−</button><strong>{selectedLine.quantity}</strong><button type="button" onClick={() => updateQty(selectedLine.local_id, 1)}>+</button></div><div className="form-grid"><label className="field">Quantity<input type="number" min="1" value={selectedLine.quantity} onChange={(e) => setQty(selectedLine.local_id, e.target.value)} /></label><label className="field">Line Discount<input type="number" step="0.01" value={selectedLine.manual_discount_amount || ''} onChange={(e) => setManualDiscountForLine(selectedLine, e.target.value)} /></label></div><div className="line-discount-actions"><button type="button" className="secondary" onClick={() => applyEligibilityDiscount(selectedLine, 'Senior')}>Senior 20% · 1 dish</button><button type="button" className="secondary" onClick={() => applyEligibilityDiscount(selectedLine, 'PWD')}>PWD 20% · 1 dish</button><button type="button" className="secondary" onClick={() => clearEligibilityDiscount(selectedLine)}>Clear discount</button></div><label className="field">Item Note<textarea value={selectedLine.note || ''} onChange={(e) => updateLine(selectedLine.local_id, { note: e.target.value })} /></label><div className="row wrap"><button type="button" className="secondary" onClick={() => { removeLine(selectedLine.local_id); setLineEditor({ open: false, lineId: '' }); }}>Remove Line</button><button type="button" className="primary" onClick={() => setLineEditor({ open: false, lineId: '' })}>Done</button></div></div></div></div>}
      {paymentOpen && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Payment" tabIndex={-1}>
        <div className="modal-card modal-card-wide payment-terminal-modal cashier-checkout">
          <div className="modal-header">
            <div><span className="cashier-payment-step">03 · Take payment</span><h2>Checkout</h2><p className="muted">{tableLabel || ORDER_TYPE_LABELS[orderType]}</p></div>
            <button type="button" className="secondary" onClick={() => setPaymentOpen(false)}>Close</button>
          </div>
          <div className="modal-form stack-tight">
            {payments.map((row, idx) => {
              const selectedFolio = selectedCheckoutFolio(row, inHouseBookings);
              const roomQuery = row.room_charge_picker_query || '';
              const matchingFolios = findCheckoutFolios(inHouseBookings, roomQuery);
              const correctionAmount = remainingForPayment(payments, idx);
              const needsReference = tenderRequiresTransactionReference(row.tender_type) && !String(row.reference_no || '').trim();
              const needsAmount = payments.length > 1 && num(row.amount_applied) <= 0;
              const needsBooking = !canSendCheckoutFolio(row, inHouseBookings, canManageCheckout);
              return <section key={idx} className={`payment-row-card checkout-tender-row${payments.length > 1 ? ' is-split-tender' : ''}`} aria-label={`Payment ${idx + 1}`}>
              <div className="checkout-tender-head">
                <h3>{payments.length > 1 ? `Payment ${idx + 1} · ${TENDER_LABELS[row.tender_type]}` : 'Payment method'}</h3>
                {payments.length > 1 && <button type="button" className="secondary" onClick={() => removePaymentRow(idx)}>Remove</button>}
              </div>
              <div className="checkout-tender-fields">
                <label className="field">Tender<select value={row.tender_type} onChange={(e) => selectTender(idx, e.target.value)}>{TENDERS.map((t) => <option key={t} value={t}>{TENDER_LABELS[t] || t}</option>)}</select></label>
                {row.tender_type !== 'room_charge' && <label className="field">Received<input type="number" inputMode="decimal" step="0.01" value={row.amount_received} onFocus={() => setPaymentPad({ paymentIndex: idx, target: 'amount_received' })} onChange={(e) => setPaymentField(idx, 'amount_received', e.target.value)} /></label>}
                <label className="field">Applied<input aria-invalid={needsAmount || undefined} aria-describedby={needsAmount ? `payment-${idx}-amount-help` : undefined} type="number" inputMode="decimal" step="0.01" value={row.amount_applied} onFocus={() => setPaymentPad({ paymentIndex: idx, target: 'amount_applied' })} onChange={(e) => setPaymentField(idx, 'amount_applied', e.target.value)} /></label>
                {tenderRequiresTransactionReference(row.tender_type) && <label className="field checkout-transaction-reference">Transaction reference (required)<input required aria-invalid={needsReference || undefined} aria-describedby={needsReference ? `payment-${idx}-reference-help` : undefined} value={row.reference_no || ''} placeholder="Enter the payment reference" onChange={(e) => setPaymentField(idx, 'reference_no', e.target.value)} /></label>}
              </div>
              {needsAmount && <p className="checkout-inline-help" id={`payment-${idx}-amount-help`}>Enter an amount applied or remove this payment.</p>}
              {needsReference && <p className="checkout-inline-help" id={`payment-${idx}-reference-help`}>Enter the {TENDER_LABELS[row.tender_type]} reference for this payment.</p>}
              <div className="checkout-tender-actions">
                {correctionAmount !== null && <button type="button" className="secondary checkout-fill" onClick={() => fitRemainingPayment(idx)}>Apply {money(correctionAmount)} to this payment</button>}
                {payments.length === 1 && <button type="button" className="secondary checkout-fill" onClick={() => fillSingleTenderAmount(idx, row.tender_type === 'cash')}>{row.tender_type === 'cash' ? 'Exact cash' : 'Apply order total'}</button>}
                {(canManageCheckout || !tenderRequiresTransactionReference(row.tender_type)) && <details className="checkout-disclosure">
                  <summary>{canManageCheckout ? (tenderRequiresTransactionReference(row.tender_type) ? 'Settlement routing' : 'Reference and routing') : 'Optional reference'}</summary>
                  <div className="checkout-tender-fields">
                    {!tenderRequiresTransactionReference(row.tender_type) && <label className="field">Reference<input value={row.reference_no || ''} onChange={(e) => setPaymentField(idx, 'reference_no', e.target.value)} /></label>}
                    {canManageCheckout && row.tender_type !== 'room_charge' && <label className="field">Settlement Account<input value={row.accounting_financial_account_id || ''} onChange={(e) => setPaymentField(idx, 'accounting_financial_account_id', e.target.value)} placeholder={row.tender_type === 'cash' ? String(currentRegister?.accounting_financial_account_id || '') : (TENDER_ACCOUNT_HINTS[row.tender_type] || 'Mapped account')} /></label>}
                  </div>
                </details>}
              </div>
              {row.tender_type === 'room_charge' && <div className="checkout-folio">
                <h4>Who should we charge?</h4>
                {needsBooking && <p className="checkout-inline-help">Select a verified booking before charging this room.</p>}
                {selectedFolio ? <div className="checkout-folio-confirm" role="status">
                  <div><span>Booking confirmed for this charge</span><strong>Room {selectedFolio.room_number} · {selectedFolio.guest_label || selectedFolio.guest_name}</strong><small>Stay date {selectedFolio.stay_date} · Charge will be sent to the guest folio.</small></div>
                  <button type="button" className="secondary" onClick={() => clearRoomChargeBooking(idx)}>Change booking</button>
                </div> : <>
                  {row.room_charge_booking_snapshot_id && <div className="checkout-folio-recovery" role="status">
                    <p>The previous booking is not verified for this shift. Select it again or choose a different booking.</p>
                    <button type="button" className="secondary" onClick={() => clearRoomChargeBooking(idx)}>Clear previous booking</button>
                  </div>}
                  {bookingStatus === 'ready' && <>
                    <label className="field">Find an in-house room or guest<input type="search" value={roomQuery} onChange={(e) => setPaymentField(idx, 'room_charge_picker_query', e.target.value)} placeholder="Room number or guest name" /></label>
                    {!roomQuery.trim() && <p className="checkout-folio-hint">Search bookings for {bookingDate}. Ask Reception to verify the guest if the booking is missing.</p>}
                    {roomQuery.trim() && matchingFolios.length === 0 && <p role="status" className="checkout-folio-hint">No matching in-house booking. Check the spelling or room number, refresh the list, or ask Reception before charging.</p>}
                    {matchingFolios.length > 0 && <ul className="checkout-folio-results" aria-label="Matching in-house bookings">
                      {matchingFolios.map((booking) => <li key={booking.id}>
                        <button type="button" className="secondary" onClick={() => applyRoomChargeBooking(idx, booking.id)}>
                          <strong>Room {booking.room_number} · {booking.guest_label || booking.guest_name}</strong><span>Use booking</span>
                        </button>
                      </li>)}
                    </ul>}
                  </>}
                  {bookingStatus !== 'ready' && <p role="status" className="checkout-folio-hint">{bookingStatus === 'loading' ? 'Checking in-house bookings…' : bookingStatus === 'offline' ? 'Offline. Save the order for later; a room charge needs a connection.' : 'Bookings are temporarily unavailable. Retry, or ask Reception to check before charging.'}</p>}
                  {bookingStatus !== 'loading' && bookingStatus !== 'offline' && <button type="button" className="secondary checkout-folio-refresh" onClick={() => setBookingRetry((n) => n + 1)}>Refresh bookings</button>}
                </>}
                {canManageCheckout && <details className="checkout-disclosure checkout-folio-manager">
                  <summary>Supervisor folio details</summary>
                  {!row.room_charge_booking_snapshot_id && <>
                    <p>Use a manual folio only after Reception confirms the guest and room. Record who confirmed it in the note.</p>
                    <div className="checkout-tender-fields">
                      <label className="field">Verified room number<input value={row.room_charge_room_number || ''} onChange={(e) => editManualRoomCharge(idx, 'room_charge_room_number', e.target.value)} /></label>
                      <label className="field">Verified guest name<input value={row.room_charge_guest_label || ''} onChange={(e) => editManualRoomCharge(idx, 'room_charge_guest_label', e.target.value)} /></label>
                      <label className="field">Stay date<input type="date" value={row.room_charge_booking_date || bookingDate} onChange={(e) => editManualRoomCharge(idx, 'room_charge_booking_date', e.target.value)} /></label>
                    </div>
                  </>}
                  <div className="checkout-tender-fields">
                    <label className="field">Service type<select value={row.room_charge_service_type || 'room_service'} onChange={(e) => setPaymentField(idx, 'room_charge_service_type', e.target.value)}>{ROOM_CHARGE_SERVICE_TYPES.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}</select></label>
                    <label className="field">Bill to<input value={row.room_charge_bill_to || ''} onChange={(e) => setPaymentField(idx, 'room_charge_bill_to', e.target.value)} /></label>
                    <label className="field">{row.room_charge_booking_snapshot_id ? 'Folio note' : 'Reception confirmation note (required)'}<textarea value={row.room_charge_note || ''} onChange={(e) => setPaymentField(idx, 'room_charge_note', e.target.value)} /></label>
                  </div>
                </details>}
              </div>}
            </section>;
            })}
            <div className="checkout-extras">
              <details className="checkout-disclosure">
                <summary>{payments.length === 1 ? 'Split payment' : 'Add payment method'}</summary>
                <p>{canAddRemaining ? <><strong>{money(splitRemaining)}</strong> still to collect. Choose how to apply the rest.</> : paymentSummary.balanced ? 'The total is covered. To split it, lower the amount applied on the current payment.' : 'Enter the amount applied to the first payment to see how much is left.'}</p>
                {canAddRemaining && <div className="checkout-split-choices">
                  {TENDERS.map((tender) => <button key={tender} type="button" className="secondary" onClick={() => addRemainingTender(tender)}>
                    <span>{TENDER_LABELS[tender]}</span><strong>{money(splitRemaining)}</strong>
                  </button>)}
                </div>}
                <button type="button" className="secondary checkout-manual-split" onClick={addPaymentRow}>Enter another payment manually</button>
              </details>
              <details className="checkout-disclosure">
                <summary>Number pad</summary>
                <div className="paypad-block">
                  <div className="checkout-pad-controls">
                    {payments.length > 1 && <label className="field">Payment<select value={paymentPad.paymentIndex} onChange={(e) => {
                      const index = Number(e.target.value);
                      setPaymentPad({ paymentIndex: index, target: payments[index]?.tender_type === 'room_charge' ? 'amount_applied' : 'amount_received' });
                    }}>{payments.map((_, idx) => <option key={idx} value={idx}>Payment {idx + 1}</option>)}</select></label>}
                    <label className="field">Edit amount<select value={activePayment.tender_type === 'room_charge' ? 'amount_applied' : paymentPad.target} onChange={(e) => setPaymentPad((prev) => ({ ...prev, target: e.target.value }))}>
                      {activePayment.tender_type !== 'room_charge' && <option value="amount_received">Received</option>}
                      <option value="amount_applied">Applied</option>
                    </select></label>
                  </div>
                  <div className="paypad-grid">{PAYPAD.map((key) => <button key={key} type="button" className="secondary paypad-key" onClick={() => applyPayPad(key)}>{key}</button>)}<button type="button" className="secondary paypad-key" aria-label="Backspace" onClick={() => applyPayPad('backspace')}>⌫</button><button type="button" className="secondary paypad-key" onClick={() => applyPayPad('clear')}>Clear</button></div>
                </div>
              </details>
              <details className="checkout-disclosure">
                <summary>Save or hold order</summary>
                <div className="row wrap checkout-split-actions"><button type="button" className="secondary" onClick={() => handleSaveDraft('draft')}>Save Draft</button><button type="button" className="secondary" onClick={() => handleSaveDraft('held')}>Hold Order</button></div>
              </details>
            </div>
          </div>
          <div className="payment-terminal-actions">
            <div className="checkout-amounts checkout-live-totals" aria-label="Payment totals">
              <div><span>Order total</span><strong>{money(cartTotals.total)}</strong></div>
              <div><span>Received entered</span><strong>{money(payments.reduce((sum, row) => sum + (row.tender_type === 'room_charge' ? 0 : num(row.amount_received)), 0))}</strong></div>
              <div><span>Remaining</span><strong>{money(Math.max(0, paymentSummary.remaining))}</strong></div>
              <div><span>Change due</span><strong>{money(totalChange)}</strong></div>
              {folioApplied > 0 && <div><span>To room folio</span><strong>{money(folioApplied)}</strong></div>}
            </div>
            {!!error && <p className="error-text" role="alert">{error}</p>}
            {paymentNeedsCheck && !error && <p className="error-text" role="alert">Payment not confirmed. Check Orders before attempting to take payment again.</p>}
            <p className={`checkout-balance${paymentSummary.balanced ? '' : ' checkout-balance-needs-amount'}`} aria-live="polite">
              {paymentSummary.balanced ? (missingTransactionReference ? `Enter the ${TENDER_LABELS[missingTransactionReference.tender_type] || 'payment'} transaction reference` : missingCheckoutFolio ? 'Verify the guest booking to continue' : emptySplitPayment ? 'Enter amounts for all payments or remove an unused payment' : 'Amount applied in full') : paymentSummary.remaining > 0 ? `${money(paymentSummary.remaining)} left to apply` : `${money(-paymentSummary.remaining)} over the order total`}
            </p>
            <button type="button" className="primary pos-pay-button" onClick={handlePay} disabled={paymentNeedsCheck || paymentSubmitting || !paymentSummary.balanced || !!missingTransactionReference || missingCheckoutFolio || emptySplitPayment}><span>{paymentSubmitting ? 'Confirming…' : folioApplied > 0 ? 'Finalize / Send to Folio' : 'Pay Now'}</span><strong aria-hidden="true">{money(cartTotals.total)}</strong></button>
          </div>
        </div>
      </div>}
      {!!receiptPreview && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Sales invoice preview" tabIndex={-1}><div className="modal-card"><div className="modal-header"><div><h2>Sales Invoice Preview</h2><p className="muted">{receiptPreview.order_no} · {receiptPreview.business_date}</p></div><button type="button" className="secondary" onClick={() => setReceiptPreview(null)}>Close</button></div><div className="modal-form stack-tight"><div className={`small ${receiptProfile.registration_status === 'registered' ? 'success-text' : 'notice-text'}`}>{receiptProfile.registration_status === 'registered' ? 'Official invoice profile active' : 'Provisional output — not valid for tax claims'}</div><div className="small muted">{receiptPreview.guest_name || 'Walk-in'} · {receiptPreview.table_label || receiptPreview.order_type}</div>{(receiptPreview.lines || []).map((line) => <div key={line.id} className="list-row"><div>{line.item_name_snapshot} × {line.quantity}{line.note ? ` · ${line.note}` : ''}</div><div>{money(line.line_total)}</div></div>)}<div className="pos-summary-row"><span>Total</span><strong>{money(receiptPreview.total_amount)}</strong></div><div className="row wrap"><button type="button" className="primary" onClick={() => printReceipt(receiptPreview)}>Print Sales Invoice</button>{!!lastReceipt && <button type="button" className="secondary" onClick={() => printReceipt({ ...lastReceipt, receipt_profile: receiptProfile })}>Reprint Last</button>}</div></div></div></div>}
      {!!closedSessionPacket && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Shift close packet" tabIndex={-1}><div className="modal-card"><div className="modal-header"><div><h2>Shift Close Packet</h2><p className="muted">{closedSessionPacket.session_code} · {closedSessionPacket.business_date}</p></div><button type="button" className="secondary" onClick={() => setClosedSessionPacket(null)}>Close</button></div><div className="modal-form stack-tight"><div className="cash-close-summary"><div className="cashier-display-card"><div className="small muted">Expected</div><div className="cashier-display-value">{money(closedSessionPacket.closing_expected_cash)}</div></div><div className="cashier-display-card"><div className="small muted">Counted</div><div className="cashier-display-value">{money(closedSessionPacket.closing_actual_cash)}</div></div><div className={`cashier-display-card ${Math.abs(num(closedSessionPacket.variance_amount)) > 0.009 ? 'warn' : 'success'}`}><div className="small muted">Variance</div><div className="cashier-display-value">{money(closedSessionPacket.variance_amount)}</div></div></div><p className="small muted">Keep this with the cash count, drops, paid-out receipts, and manager handover notes.</p><div className="row wrap"><button type="button" className="primary" onClick={() => printCloseSessionPacket(closedSessionPacket)}>Print Close Packet</button><button type="button" className="secondary" onClick={() => setClosedSessionPacket(null)}>Done</button></div></div></div></div>}
      {variantPicker.open && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Choose item variation" tabIndex={-1}><div className="modal-card modal-card-medium pos-config-modal"><div className="modal-header"><div><h2>{variantPicker.label}</h2></div><button type="button" className="secondary" onClick={() => setVariantPicker({ open: false, label: '', items: [], action: 'order' })}>Close</button></div><div className="modal-form"><div className="pos-config-options">{variantPicker.items.map((item) => <button key={item.id} type="button" className="stat-chip pos-config-option" onClick={() => { setVariantPicker({ open: false, label: '', items: [], action: 'order' }); openConfiguratorForItem(item); }}>{getVariantLabel(item)}</button>)}</div></div></div></div>}
      {moneyDrop.open && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Money drop" tabIndex={-1}><div className="modal-card action-dialog"><div className="modal-header"><div><span className="eyebrow">Shift cash</span><h2>Money Drop</h2><p className="muted">Move counted cash out of {currentSession?.register_name || currentSession?.session_code}.</p></div><button type="button" className="icon-close secondary" aria-label="Close money drop" onClick={() => setMoneyDrop({ open: false, amount: '', to_accounting_financial_account_id: '', note: '', reference_no: '' })}>×</button></div><div className="modal-body stack-tight">{!moneyDropAccounts.length && <div className="card warn" role="status"><strong>No safe or bank destination is available</strong><div className="small">Accounting can be offline while selling, but a money drop needs a mapped destination for the cash audit trail. Restore the Accounting connection or configure the destination before recording this drop.</div></div>}<div className="form-grid"><label className="field">Amount<input type="number" step="0.01" min="0" inputMode="decimal" value={moneyDrop.amount} onChange={(e) => setMoneyDrop((prev) => ({ ...prev, amount: e.target.value }))} autoFocus /></label><label className="field">Destination safe or bank<select disabled={!moneyDropAccounts.length} value={moneyDrop.to_accounting_financial_account_id} onChange={(e) => setMoneyDrop((prev) => ({ ...prev, to_accounting_financial_account_id: e.target.value }))}><option value="">Choose destination…</option>{moneyDropAccounts.map((row) => <option key={row.id} value={row.id}>{row.name || row.account_name || `Account ${row.id}`} · {row.code || row.account_code || row.account_type}</option>)}</select></label><label className="field">Envelope / reference<input value={moneyDrop.reference_no} onChange={(e) => setMoneyDrop((prev) => ({ ...prev, reference_no: e.target.value }))} placeholder="Drop bag or envelope number" /></label></div><label className="field">Handover note<textarea value={moneyDrop.note} onChange={(e) => setMoneyDrop((prev) => ({ ...prev, note: e.target.value }))} placeholder="Counted by, received by, or other handover details" /></label><div className="action-review"><span>Review</span><strong>{money(moneyDrop.amount)} → {selectedMoneyDropAccount?.name || 'Choose a destination'}</strong><small>{moneyDrop.reference_no || 'No envelope/reference entered'}</small></div></div><div className="modal-actions"><button type="button" className="secondary" onClick={() => setMoneyDrop({ open: false, amount: '', to_accounting_financial_account_id: '', note: '', reference_no: '' })}>Cancel</button><button type="button" className="primary" disabled={num(moneyDrop.amount, 0) <= 0 || !moneyDrop.to_accounting_financial_account_id} onClick={handleMoneyDrop}>Record Money Drop</button></div></div></div>}
      {paidOut.open && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Paid out expense" tabIndex={-1}><div className="modal-card action-dialog"><div className="modal-header"><div><span className="eyebrow">Drawer expense</span><h2>Paid Out</h2><p className="muted">Record money removed from {currentSession?.register_name || currentSession?.session_code}.</p></div><button type="button" className="icon-close secondary" aria-label="Close paid out" onClick={() => setPaidOut({ open: false, amount: '', category: '', note: '', reference_no: '' })}>×</button></div><div className="modal-body stack-tight"><div className="form-grid"><label className="field">Amount<input type="number" step="0.01" min="0" inputMode="decimal" value={paidOut.amount} onChange={(e) => setPaidOut((prev) => ({ ...prev, amount: e.target.value }))} autoFocus /></label><label className="field">Category<select value={paidOut.category} onChange={(e) => setPaidOut((prev) => ({ ...prev, category: e.target.value }))}><option value="">Choose category…</option><option value="Emergency Purchase">Emergency Purchase</option><option value="Cafe Supplies">Cafe Supplies</option><option value="Kitchen Supplies">Kitchen Supplies</option><option value="Transportation">Transportation</option><option value="Maintenance">Maintenance</option><option value="Other Expense">Other Expense</option></select></label><label className="field">Receipt / reference number<input value={paidOut.reference_no} onChange={(e) => setPaidOut((prev) => ({ ...prev, reference_no: e.target.value }))} placeholder="Required" /></label></div><label className="field">Expense and approval note<textarea value={paidOut.note} onChange={(e) => setPaidOut((prev) => ({ ...prev, note: e.target.value }))} placeholder="What was purchased and who approved it" /></label><div className="action-review"><span>Review</span><strong>{money(paidOut.amount)} · {paidOut.category || 'Choose a category'}</strong><small>{paidOut.reference_no ? `Reference ${paidOut.reference_no}` : 'Receipt/reference required'}</small></div></div><div className="modal-actions"><button type="button" className="secondary" onClick={() => setPaidOut({ open: false, amount: '', category: '', note: '', reference_no: '' })}>Cancel</button><button type="button" className="primary" disabled={num(paidOut.amount, 0) <= 0 || !paidOut.category || !paidOut.reference_no.trim()} onClick={handlePaidOut}>Record Paid Out</button></div></div></div>}
      {quickClose.open && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Close register session" tabIndex={-1}><div className="modal-card modal-card-medium close-session-dialog"><div className="modal-header"><div><span className="eyebrow">End of shift</span><h2>Count and Close Session</h2><p className="muted">{currentSession?.session_code} · Business date {currentSession?.business_date}</p></div><button type="button" className="icon-close secondary" aria-label="Close session dialog" onClick={() => setQuickClose({ open: false, closing_actual_cash: '', closing_note: '', variance_note: '', sign_off_name: '', sign_off_role: '', print_packet: true, manual_total: false, denominations: {} })}>×</button></div><div className="modal-body close-session-body stack-tight"><div className="cash-close-summary"><div className="cashier-display-card"><div className="small muted">Expected</div><div className="cashier-display-value">{money(currentSession?.closing_expected_cash)}</div></div><div className="cashier-display-card"><div className="small muted">Counted</div><div className="cashier-display-value">{money(quickClose.closing_actual_cash)}</div></div><div className={`cashier-display-card ${Math.abs(num(quickClose.closing_actual_cash) - num(currentSession?.closing_expected_cash)) > 0.009 ? 'warn' : 'success'}`}><div className="small muted">Variance</div><div className="cashier-display-value">{money(num(quickClose.closing_actual_cash) - num(currentSession?.closing_expected_cash))}</div></div></div><section className="close-session-step"><div className="step-heading"><span>1</span><div><strong>Count drawer cash</strong><small>Enter the quantity for each denomination.</small></div></div><div className="cash-denom-grid">{CASH_DENOMS.map((amount) => <label key={amount} className="field cash-denom-field"><span>{money(amount)}</span><input type="number" min="0" inputMode="numeric" placeholder="0" value={quickClose.denominations?.[amount] || ''} onChange={(e) => setQuickCloseDenom(amount, e.target.value)} /></label>)}</div><label className="check-row"><input type="checkbox" checked={!!quickClose.manual_total} onChange={(e) => setQuickClose((prev) => ({ ...prev, manual_total: e.target.checked }))} /><span>Use a manual counted total instead</span></label>{quickClose.manual_total && <label className="field">Manual Counted Cash<input type="number" step="0.01" value={quickClose.closing_actual_cash} onChange={(e) => setQuickClose((prev) => ({ ...prev, closing_actual_cash: e.target.value }))} /></label>}</section><section className="close-session-step"><div className="step-heading"><span>2</span><div><strong>Sign off and review</strong><small>Explain any variance before closing the drawer.</small></div></div><div className="form-grid"><label className="field">Variance Note<textarea value={quickClose.variance_note} onChange={(e) => setQuickClose((prev) => ({ ...prev, variance_note: e.target.value }))} placeholder="Required if counted cash is short or over" /></label><label className="field">Close Note<textarea value={quickClose.closing_note} onChange={(e) => setQuickClose((prev) => ({ ...prev, closing_note: e.target.value }))} placeholder="End-of-shift handover or investigation context" /></label><label className="field">Sign-off Name<input value={quickClose.sign_off_name} onChange={(e) => setQuickClose((prev) => ({ ...prev, sign_off_name: e.target.value }))} placeholder="Cashier or manager name" /></label><label className="field">Sign-off Role<input value={quickClose.sign_off_role} onChange={(e) => setQuickClose((prev) => ({ ...prev, sign_off_role: e.target.value }))} placeholder="Cashier / Manager" /></label></div><label className="check-row"><input type="checkbox" checked={!!quickClose.print_packet} onChange={(e) => setQuickClose((prev) => ({ ...prev, print_packet: e.target.checked }))} /><span>Print close packet after closing</span></label></section></div><div className="modal-actions"><button type="button" className="secondary" onClick={() => setQuickClose({ open: false, closing_actual_cash: '', closing_note: '', variance_note: '', sign_off_name: '', sign_off_role: '', print_packet: true, manual_total: false, denominations: {} })}>Cancel</button><button type="button" className="primary" onClick={handleQuickClose}>Close Session</button></div></div></div>}
      {configurator.open && configurator.item && configurator.profile && configurator.selections && <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Configure menu item" tabIndex={-1}><div className="modal-card modal-card-medium pos-config-modal"><div className="modal-header"><div><h2>{configurator.group?.label || configurator.item.menu_item_name || configurator.item.display_name}</h2><p className="muted">{money(configurator.item.price)} base</p></div><button type="button" className="secondary" onClick={() => setConfigurator({ open: false, group: null, item: null, profile: null, selections: null })}>Close</button></div><div className="modal-form stack-tight"><div className="pos-config-hero">{itemPhotoUrl(configurator.item) ? <img src={itemPhotoUrl(configurator.item)} alt="" onError={(event) => { event.currentTarget.remove(); }} /> : <span>{String(configurator.item.display_name || configurator.item.menu_item_name || '?').slice(0, 1).toUpperCase()}</span>}<div><strong>{configurator.item.display_name || configurator.item.menu_item_name}</strong><p className="muted">{(configurator.group?.items || []).length > 1 ? 'Choose the variation first, then add modifiers.' : selectedConfigGroups.length ? 'Customize only what the guest asks for.' : 'Simple item. Choose quantity and add.'}</p></div></div>{(configurator.group?.items || []).length > 1 && <div className="pos-config-group"><div className="row" style={{ justifyContent: 'space-between' }}><strong>Variation</strong><span className="small muted">Choose one</span></div><div className="pos-config-options">{configurator.group.items.map((item) => <button key={item.id} type="button" className={`stat-chip pos-config-option ${String(item.id) === String(configurator.item.id) ? 'active' : ''}`} onClick={() => { const profile = getProductProfile(item); setConfigurator((prev) => ({ ...prev, item, profile, selections: createDefaultSelections(profile) })); }}>{getVariantLabel(item)} · {money(item.price)}</button>)}</div></div>}{selectedConfigGroups.map((group) => <div className="pos-config-group" key={group.id}><div className="row" style={{ justifyContent: 'space-between' }}><strong>{group.label}</strong><span className="small muted">{group.required ? 'Required' : 'Optional'} · {group.mode === 'multi' ? 'Choose any' : 'Choose one'}</span></div><div className="pos-config-options">{(group.options || []).map((option) => { const current = configurator.selections.selected[group.id]; const selected = group.mode === 'multi' ? (Array.isArray(current) && current.includes(option.label)) : current === option.label; return <button key={option.label} type="button" className={`stat-chip pos-config-option ${selected ? 'active' : ''}`} onClick={() => setConfigurator((prev) => { const currentSelected = prev.selections.selected[group.id]; let nextValue = option.label; if (group.mode === 'multi') { const nextSet = new Set(Array.isArray(currentSelected) ? currentSelected : []); if (nextSet.has(option.label)) nextSet.delete(option.label); else nextSet.add(option.label); nextValue = Array.from(nextSet); } return { ...prev, selections: { ...prev.selections, selected: { ...prev.selections.selected, [group.id]: nextValue } } }; })}>{option.label}{num(option.price_delta) ? ` · +${money(option.price_delta)}` : ''}</button>; })}</div></div>)}<div className="quantity-section"><span>Quantity</span><div className="quantity-picker"><button type="button" onClick={() => setConfigurator((prev) => ({ ...prev, selections: { ...prev.selections, quantity: Math.max(1, num(prev.selections.quantity, 1) - 1) } }))}>−</button><strong>{configurator.selections.quantity}</strong><button type="button" onClick={() => setConfigurator((prev) => ({ ...prev, selections: { ...prev.selections, quantity: num(prev.selections.quantity, 1) + 1 } }))}>+</button></div></div><label className="field">{configurator.profile.prompt_note_label || 'Special Request'}<input value={configurator.selections.custom_note} onChange={(e) => setConfigurator((prev) => ({ ...prev, selections: { ...prev.selections, custom_note: e.target.value } }))} placeholder="Optional note" /></label>{configurator.editLineId && selectedLine && <div className="pos-config-group line-discount-panel"><div className="row" style={{ justifyContent: "space-between" }}><strong>Line discount</strong><span className="small muted">Senior/PWD or manager discount</span></div><label className="field">Manual Discount<input type="number" step="0.01" value={selectedLine.manual_discount_amount || ""} onChange={(e) => setManualDiscountForLine(selectedLine, e.target.value)} /></label><div className="line-discount-actions"><button type="button" className="secondary" onClick={() => applyEligibilityDiscount(selectedLine, "Senior")}>Senior 20% · 1 dish</button><button type="button" className="secondary" onClick={() => applyEligibilityDiscount(selectedLine, "PWD")}>PWD 20% · 1 dish</button><button type="button" className="secondary" onClick={() => clearEligibilityDiscount(selectedLine)}>Clear discount</button></div></div>}<div className="configurator-footer"><strong>{money(configuratorTotal)}</strong><button type="button" className="primary pos-config-add" onClick={() => addConfiguredItem(configurator.item, configurator.profile, configurator.selections)}>{configurator.editLineId ? "Update Line" : "Add to Order"}</button></div></div></div></div>}
      <ManagerOverrideModal open={overrideModal.open} title={overrideModal.title} subtitle={overrideModal.subtitle} actionLabel="Approve Override" onApprove={handleOverrideApproved} onClose={() => setOverrideModal({ open: false, title: '', subtitle: '' })} />
    </div>
  );
}
