/**
 * stat1090 Frontend Controller
 * Handles exact time range selection (From & Till), presets, auto-refresh, modal zoom, and theme toggling.
 */

// Application State
let currentMode = 'preset'; // 'preset' or 'custom'
let activePreset = '2h';
let customFrom = null;
let customTill = null;
let heartbeatTimer = null;
let refreshTimer = null;
let refreshIntervalSeconds = parseInt(localStorage.getItem('stat1090_refresh') || '0', 10);
let activeTheme = localStorage.getItem('stat1090_theme') || 'dark';

const GRAPH_TYPES = ['signal', 'range', 'aircraft', 'traffic', 'cpu', 'temperature', 'sensor', 'humidity', 'memory'];
let graphVisibility = JSON.parse(localStorage.getItem('stat1090_graph_visibility') || '{}');

GRAPH_TYPES.forEach(type => {
    if (graphVisibility[type] === undefined) {
        graphVisibility[type] = true;
    }
});

const PRESET_LABELS = {
    '2h': 'Last 2 Hours',
    '8h': 'Last 8 Hours',
    '24h': 'Last 24 Hours',
    '7d': 'Last 7 Days'
};

document.addEventListener('DOMContentLoaded', () => {
    initTheme();
    initGraphVisibility();
    initDragAndDrop();
    initDateTimeInputs();
    parseUrlParameters();
    initRefreshButtons();
    refreshGraphs();
    startAutoRefresh();
    startHeartbeat();
    initDropdownListeners();
});

/**
 * Initialize theme state on load
 */
function initTheme() {
    applyTheme(activeTheme);
}

/**
 * Toggle between Dark and Bright (Light) themes
 */
function toggleTheme() {
    activeTheme = (activeTheme === 'dark') ? 'light' : 'dark';
    localStorage.setItem('stat1090_theme', activeTheme);
    applyTheme(activeTheme);
    refreshGraphs();
}

/**
 * Apply theme to document attribute and update toggle UI
 */
function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);

    const sunIcon = document.getElementById('theme-icon-sun');
    const moonIcon = document.getElementById('theme-icon-moon');
    const toggleBtn = document.getElementById('theme-toggle-btn');

    if (theme === 'light') {
        if (sunIcon) sunIcon.style.display = 'none';
        if (moonIcon) moonIcon.style.display = 'inline-block';
        if (toggleBtn) toggleBtn.setAttribute('title', 'Switch to Dark theme');
    } else {
        if (sunIcon) sunIcon.style.display = 'inline-block';
        if (moonIcon) moonIcon.style.display = 'none';
        if (toggleBtn) toggleBtn.setAttribute('title', 'Switch to Bright theme');
    }
}

/**
 * Initialize datetime-local inputs with 24-hour military default (last 2 hours).
 */
function initDateTimeInputs() {
    const now = new Date();
    const past2h = new Date(now.getTime() - (2 * 60 * 60 * 1000));

    document.getElementById('till-time').value = toDatetimeLocalString(now);
    document.getElementById('from-time').value = toDatetimeLocalString(past2h);
}

/**
 * Helper to convert Date object to format required by <input type="datetime-local"> (YYYY-MM-DDTHH:mm)
 */
function toDatetimeLocalString(date) {
    const pad = (n) => n < 10 ? '0' + n : n;
    const year = date.getFullYear();
    const month = pad(date.getMonth() + 1);
    const day = pad(date.getDate());
    const hours = pad(date.getHours());
    const minutes = pad(date.getMinutes());
    return `${year}-${month}-${day}T${hours}:${minutes}`;
}

/**
 * Parse URL params to support deep linking with ?from=...&till=... or ?preset=...
 */
function parseUrlParameters() {
    const params = new URLSearchParams(window.location.search);
    
    if (params.has('from') && params.has('till')) {
        currentMode = 'custom';
        customFrom = params.get('from');
        customTill = params.get('till');

        document.getElementById('from-time').value = customFrom;
        document.getElementById('till-time').value = customTill;

        document.querySelectorAll('.btn-preset').forEach(btn => btn.classList.remove('active'));
    } else if (params.has('preset') || params.has('timeframe')) {
        const preset = params.get('preset') || params.get('timeframe');
        if (PRESET_LABELS[preset]) {
            selectPreset(preset, false);
        }
    }
}

/**
 * Helper to update From & Till datetime-local inputs to reflect current preset time window
 */
function updatePresetInputTimes(presetKey) {
    const now = new Date();
    let fromDate = new Date();
    const hoursMatch = presetKey.match(/^(\d+)h$/);
    const daysMatch = presetKey.match(/^(\d+)d$/);
    const minsMatch = presetKey.match(/^(\d+)m$/);

    if (hoursMatch) {
        fromDate.setTime(now.getTime() - parseInt(hoursMatch[1], 10) * 3600 * 1000);
    } else if (daysMatch) {
        fromDate.setTime(now.getTime() - parseInt(daysMatch[1], 10) * 24 * 3600 * 1000);
    } else if (minsMatch) {
        fromDate.setTime(now.getTime() - parseInt(minsMatch[1], 10) * 60 * 1000);
    }

    const tillElem = document.getElementById('till-time');
    const fromElem = document.getElementById('from-time');
    if (tillElem) tillElem.value = toDatetimeLocalString(now);
    if (fromElem) fromElem.value = toDatetimeLocalString(fromDate);
}

/**
 * Handle quick preset button click
 */
function selectPreset(presetKey, triggerRefresh = true) {
    currentMode = 'preset';
    activePreset = presetKey;

    // Highlight active preset button
    document.querySelectorAll('.btn-preset').forEach(btn => {
        if (btn.getAttribute('data-range') === presetKey) {
            btn.classList.add('active');
        } else {
            btn.classList.remove('active');
        }
    });

    updatePresetInputTimes(presetKey);

    updateUrlParams({ preset: presetKey, from: null, till: null });

    if (triggerRefresh) {
        refreshGraphs();
    }
}

/**
 * Apply custom From & Till range submitted via form
 */
function applyCustomRange(event) {
    if (event) event.preventDefault();

    const fromVal = document.getElementById('from-time').value;
    const tillVal = document.getElementById('till-time').value;

    if (!fromVal || !tillVal) {
        alert('Please select both From and Till date-time values.');
        return;
    }

    const fromDate = new Date(fromVal);
    const tillDate = new Date(tillVal);

    if (fromDate >= tillDate) {
        alert('The "From" (Start) date-time must be earlier than "Till" (End) date-time.');
        return;
    }

    currentMode = 'custom';
    customFrom = fromVal;
    customTill = tillVal;

    document.querySelectorAll('.btn-preset').forEach(btn => btn.classList.remove('active'));

    updateUrlParams({ from: fromVal, till: tillVal, preset: null });

    refreshGraphs();
}

/**
 * Quick button to set "Till" input to right now and re-apply range
 */
function setLiveNow() {
    const now = new Date();
    document.getElementById('till-time').value = toDatetimeLocalString(now);
    applyCustomRange();
}

/**
 * Shift current From & Till timeframe back by 1 day (24 hours) and disable auto refresh
 */
function shiftBack1d() {
    if (currentMode === 'preset') {
        updatePresetInputTimes(activePreset);
    }

    let fromVal = document.getElementById('from-time').value;
    let tillVal = document.getElementById('till-time').value;

    if (!fromVal || !tillVal) {
        const now = new Date();
        const past2h = new Date(now.getTime() - (2 * 60 * 60 * 1000));
        tillVal = toDatetimeLocalString(now);
        fromVal = toDatetimeLocalString(past2h);
    }

    const fromDate = new Date(fromVal);
    const tillDate = new Date(tillVal);

    if (isNaN(fromDate.getTime()) || isNaN(tillDate.getTime())) {
        return;
    }

    const ONE_DAY_MS = 24 * 60 * 60 * 1000;
    const newFromDate = new Date(fromDate.getTime() - ONE_DAY_MS);
    const newTillDate = new Date(tillDate.getTime() - ONE_DAY_MS);

    document.getElementById('from-time').value = toDatetimeLocalString(newFromDate);
    document.getElementById('till-time').value = toDatetimeLocalString(newTillDate);

    setRefreshInterval(0);
    applyCustomRange();
}

/**
 * Update browser URL without reloading page
 */
function updateUrlParams(paramsObj) {
    const url = new URL(window.location);
    Object.keys(paramsObj).forEach(key => {
        if (paramsObj[key] === null) {
            url.searchParams.delete(key);
        } else {
            url.searchParams.set(key, paramsObj[key]);
        }
    });
    window.history.replaceState({}, '', url);
}

/**
 * Helper to get the correct API URL depending on root (/) or subpath (/stat1090/) deployment
 */
function getApiGraphUrl(type, fromQuery, tillQuery, timestamp) {
    let basePath = window.location.pathname;
    basePath = basePath.replace(/\/index\.html$/, '');
    if (!basePath.endsWith('/')) {
        basePath += '/';
    }
    const endpoint = `${basePath}api/graph`;
    return `${endpoint}?type=${type}&from=${encodeURIComponent(fromQuery)}&till=${encodeURIComponent(tillQuery)}&theme=${encodeURIComponent(activeTheme)}&_t=${timestamp}`;
}

/**
 * Refresh graph images based on active state (Preset or Custom Range)
 */
function refreshGraphs() {
    const timestamp = Math.floor(Date.now() / 1000);

    let fromQuery = activePreset;
    let tillQuery = 'now';
    let displayRangeText = '';

    const modeBadge = document.getElementById('mode-badge');
    const rangeDisplay = document.getElementById('active-range-display');

    if (currentMode === 'custom' && customFrom && customTill) {
        fromQuery = customFrom;
        tillQuery = customTill;
        displayRangeText = `${formatDateDisplay(customFrom)}  ➜  ${formatDateDisplay(customTill)}`;
        if (modeBadge) {
            modeBadge.textContent = 'CUSTOM';
            modeBadge.className = 'badge badge-custom';
        }
    } else {
        updatePresetInputTimes(activePreset);
        displayRangeText = PRESET_LABELS[activePreset] || activePreset;
        if (modeBadge) {
            modeBadge.textContent = 'PRESET';
            modeBadge.className = 'badge badge-accent';
        }
    }

    if (rangeDisplay) {
        rangeDisplay.textContent = displayRangeText;
    }

    // Fetch and reload active visible graphs
    GRAPH_TYPES.forEach(type => {
        if (graphVisibility[type] === false) return;

        const loader = document.getElementById(`loader-${type}`);
        const img = document.getElementById(`img-${type}`);

        if (loader) loader.classList.add('active');

        const srcUrl = getApiGraphUrl(type, fromQuery, tillQuery, timestamp);

        const tempImg = new Image();
        tempImg.onload = () => {
            if (img) img.src = srcUrl;
            if (loader) loader.classList.remove('active');
        };
        tempImg.onerror = () => {
            if (loader) loader.classList.remove('active');
            checkHeartbeat();
        };
        tempImg.src = srcUrl;
    });

    // Update timestamp badge in 24-hour military time (e.g. 17:08:29)
    const timeStr = formatMilitaryTime(new Date());
    const updatedBadge = document.getElementById('last-updated');
    if (updatedBadge) {
        updatedBadge.textContent = `Updated: ${timeStr}`;
    }
}

function formatMilitaryTime(d = new Date()) {
    const pad = (n) => n < 10 ? '0' + n : n;
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function formatDateDisplay(isoStr) {
    if (!isoStr) return '';
    const d = new Date(isoStr);
    if (isNaN(d.getTime())) return isoStr;
    const pad = (n) => n < 10 ? '0' + n : n;
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/**
 * Handle auto-refresh interval buttons UI and state
 */
function initRefreshButtons() {
    updateRefreshButtonUI(refreshIntervalSeconds);
}

function setRefreshInterval(valSeconds) {
    refreshIntervalSeconds = parseInt(valSeconds, 10);
    localStorage.setItem('stat1090_refresh', refreshIntervalSeconds);
    updateRefreshButtonUI(refreshIntervalSeconds);
    startAutoRefresh();
}

function updateRefreshButtonUI(seconds) {
    document.querySelectorAll('.btn-refresh').forEach(btn => {
        const intervalVal = parseInt(btn.getAttribute('data-interval'), 10);
        if (intervalVal === seconds) {
            btn.classList.add('active');
        } else {
            btn.classList.remove('active');
        }
    });
}

function startAutoRefresh() {
    if (refreshTimer) {
        clearInterval(refreshTimer);
        refreshTimer = null;
    }

    if (refreshIntervalSeconds > 0) {
        refreshTimer = setInterval(() => {
            if (currentMode === 'preset') {
                const now = new Date();
                document.getElementById('till-time').value = toDatetimeLocalString(now);
            }
            refreshGraphs();
        }, refreshIntervalSeconds * 1000);
    }
}

/**
 * Save/Download Graph PNG Image with formatted filename
 */
function saveGraphImage(type, buttonEl) {
    const imgEl = document.getElementById(`img-${type}`);
    if (!imgEl || !imgEl.src) return;

    const filename = generateSaveFilename(type);

    fetch(imgEl.src)
        .then(response => response.blob())
        .then(blob => {
            const blobUrl = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = blobUrl;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
        })
        .catch(err => {
            console.error('Failed to download graph image:', err);
            const a = document.createElement('a');
            a.href = imgEl.src;
            a.download = filename;
            a.target = '_blank';
            a.click();
        });
}

function generateSaveFilename(type) {
    const now = new Date();
    const tillStr = formatDateNoColons(now);
    let fromStr = '';

    if (currentMode === 'custom' && customFrom && customTill) {
        const dFrom = new Date(customFrom);
        const dTill = new Date(customTill);
        if (!isNaN(dFrom.getTime())) {
            fromStr = formatDateNoColons(dFrom);
        } else {
            fromStr = String(customFrom).replace(/:/g, '');
        }
        if (!isNaN(dTill.getTime())) {
            tillStr = formatDateNoColons(dTill);
        } else {
            tillStr = String(customTill).replace(/:/g, '');
        }
    } else {
        let durationMs = 2 * 60 * 60 * 1000; // default 2h
        if (activePreset === '2h') durationMs = 2 * 60 * 60 * 1000;
        else if (activePreset === '8h') durationMs = 8 * 60 * 60 * 1000;
        else if (activePreset === '24h') durationMs = 24 * 60 * 60 * 1000;
        else if (activePreset === '7d') durationMs = 7 * 24 * 60 * 60 * 1000;

        const dFrom = new Date(now.getTime() - durationMs);
        fromStr = formatDateNoColons(dFrom);
    }

    return `stat1090_${type}_${fromStr}_${tillStr}.png`;
}

function formatDateNoColons(dObj) {
    const pad = (n) => n < 10 ? '0' + n : n;
    return `${dObj.getFullYear()}-${pad(dObj.getMonth()+1)}-${pad(dObj.getDate())}T${pad(dObj.getHours())}${pad(dObj.getMinutes())}`;
}

/**
 * Modal Lightbox Viewer
 */
function openModal(graphType) {
    let fromQuery = activePreset;
    let tillQuery = 'now';

    if (currentMode === 'custom' && customFrom && customTill) {
        fromQuery = customFrom;
        tillQuery = customTill;
    }

    const timestamp = Math.floor(Date.now() / 1000);
    const srcUrl = getApiGraphUrl(graphType, fromQuery, tillQuery, timestamp);

    const titles = {
        'range': 'Reception Range (Nautical Miles)',
        'signal': 'Signal Level (dBFS)',
        'aircraft': 'Aircrafts Tracked',
        'messages': 'Message Rate (Messages/Second)',
        'tracks': 'Tracks Seen (Tracks/Hour)',
        'traffic': 'Landings & Departures (Hourly)',
        'cpu': 'Decoder CPU Usage',
        'temperature': 'System Temperature',
        'sensor': 'Ambient Temperature',
        'humidity': 'Ambient Humidity',
        'memory': 'Memory Utilization'
    };

    document.getElementById('modal-title').textContent = titles[graphType] || 'Graph Details';
    document.getElementById('modal-img').src = srcUrl;
    document.getElementById('graph-modal').classList.add('active');
}

function closeModal(event) {
    document.getElementById('graph-modal').classList.remove('active');
}

/**
 * Initialize graph visibility state and UI toggles
 */
function initGraphVisibility() {
    GRAPH_TYPES.forEach(type => {
        const isVisible = graphVisibility[type] !== false;
        const checkbox = document.getElementById(`toggle-graph-${type}`);
        const card = document.getElementById(`card-${type}`);
        
        if (checkbox) checkbox.checked = isVisible;
        if (card) {
            if (isVisible) {
                card.classList.remove('hidden');
            } else {
                card.classList.add('hidden');
            }
        }
    });
}

function toggleGraphVisibility(type, isVisible) {
    graphVisibility[type] = isVisible;
    localStorage.setItem('stat1090_graph_visibility', JSON.stringify(graphVisibility));
    
    const card = document.getElementById(`card-${type}`);
    if (card) {
        if (isVisible) {
            card.classList.remove('hidden');
            const img = document.getElementById(`img-${type}`);
            if (img && (!img.src || img.src === window.location.href)) {
                refreshGraphs();
            }
        } else {
            card.classList.add('hidden');
        }
    }
}

function toggleAllGraphs(showAll) {
    GRAPH_TYPES.forEach(type => {
        graphVisibility[type] = showAll;
        const checkbox = document.getElementById(`toggle-graph-${type}`);
        if (checkbox) checkbox.checked = showAll;
        const card = document.getElementById(`card-${type}`);
        if (card) {
            if (showAll) card.classList.remove('hidden');
            else card.classList.add('hidden');
        }
    });
    localStorage.setItem('stat1090_graph_visibility', JSON.stringify(graphVisibility));
    if (showAll) {
        refreshGraphs();
    }
}

function positionDropdown() {
    const dropdown = document.getElementById('graph-settings-dropdown');
    if (!dropdown) return;
    const wrapper = dropdown.parentElement;
    if (!wrapper) return;

    dropdown.style.left = '';
    dropdown.style.right = '0';
    dropdown.style.maxWidth = '';

    const viewportWidth = window.innerWidth;
    const padding = 12;
    const wrapperRect = wrapper.getBoundingClientRect();

    const maxAllowedWidth = viewportWidth - (padding * 2);
    dropdown.style.maxWidth = `${maxAllowedWidth}px`;
    const dropdownWidth = Math.min(dropdown.offsetWidth || 250, maxAllowedWidth);

    let targetX = wrapperRect.right - dropdownWidth;

    const minX = padding;
    const maxX = viewportWidth - dropdownWidth - padding;
    targetX = Math.max(minX, Math.min(targetX, maxX));

    const leftOffset = targetX - wrapperRect.left;

    dropdown.style.left = `${leftOffset}px`;
    dropdown.style.right = 'auto';
}

function toggleGraphSettingsMenu(event) {
    if (event) event.stopPropagation();
    const dropdown = document.getElementById('graph-settings-dropdown');
    if (dropdown) {
        const isActive = dropdown.classList.toggle('active');
        if (isActive) {
            positionDropdown();
        }
    }
}

function initDropdownListeners() {
    document.addEventListener('click', (e) => {
        const dropdown = document.getElementById('graph-settings-dropdown');
        const btn = document.getElementById('graph-settings-btn');
        if (dropdown && dropdown.classList.contains('active')) {
            if (!dropdown.contains(e.target) && !btn.contains(e.target)) {
                dropdown.classList.remove('active');
            }
        }
    });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            const dropdown = document.getElementById('graph-settings-dropdown');
            if (dropdown) dropdown.classList.remove('active');
        }
    });
    window.addEventListener('resize', () => {
        const dropdown = document.getElementById('graph-settings-dropdown');
        if (dropdown && dropdown.classList.contains('active')) {
            positionDropdown();
        }
    });
}

/**
 * Drag & Drop Reordering for Graph Cards
 */
let graphOrder = JSON.parse(localStorage.getItem('stat1090_graph_order') || '[]');

function initDragAndDrop() {
    const grid = document.getElementById('graphs-grid');
    if (!grid) return;

    if (Array.isArray(graphOrder) && graphOrder.length > 0) {
        applyGraphOrder(grid);
    }

    const cards = grid.querySelectorAll('.graph-card');
    let draggedCard = null;

    cards.forEach(card => {
        card.setAttribute('draggable', 'true');

        card.querySelectorAll('button, img, svg').forEach(el => {
            el.setAttribute('draggable', 'false');
        });

        card.addEventListener('dragstart', (e) => {
            draggedCard = card;
            card.classList.add('dragging');
            e.dataTransfer.effectAllowed = 'move';
            const type = card.getAttribute('data-type') || card.id.replace('card-', '');
            e.dataTransfer.setData('text/plain', type);
        });

        card.addEventListener('dragend', () => {
            if (draggedCard) {
                draggedCard.classList.remove('dragging');
                draggedCard = null;
            }
            cards.forEach(c => c.classList.remove('drag-over-above', 'drag-over-below'));
            saveCurrentGraphOrder();
        });

        card.addEventListener('dragover', (e) => {
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
            if (!draggedCard || draggedCard === card) return;

            const rect = card.getBoundingClientRect();
            const midpoint = rect.top + rect.height / 2;

            cards.forEach(c => c.classList.remove('drag-over-above', 'drag-over-below'));
            if (e.clientY < midpoint) {
                card.classList.add('drag-over-above');
            } else {
                card.classList.add('drag-over-below');
            }
        });

        card.addEventListener('dragleave', () => {
            card.classList.remove('drag-over-above', 'drag-over-below');
        });

        card.addEventListener('drop', (e) => {
            e.preventDefault();
            card.classList.remove('drag-over-above', 'drag-over-below');

            if (!draggedCard || draggedCard === card) return;

            const rect = card.getBoundingClientRect();
            const midpoint = rect.top + rect.height / 2;

            if (e.clientY < midpoint) {
                grid.insertBefore(draggedCard, card);
            } else {
                grid.insertBefore(draggedCard, card.nextSibling);
            }

            saveCurrentGraphOrder();
        });
    });
}

function saveCurrentGraphOrder() {
    const grid = document.getElementById('graphs-grid');
    if (!grid) return;

    const currentCards = Array.from(grid.querySelectorAll('.graph-card'));
    const order = currentCards.map(c => c.getAttribute('data-type') || c.id.replace('card-', ''));
    localStorage.setItem('stat1090_graph_order', JSON.stringify(order));

    GRAPH_TYPES.sort((a, b) => {
        const idxA = order.indexOf(a);
        const idxB = order.indexOf(b);
        if (idxA === -1) return 1;
        if (idxB === -1) return -1;
        return idxA - idxB;
    });
}

function applyGraphOrder(grid) {
    if (!Array.isArray(graphOrder) || graphOrder.length === 0) return;

    const cardMap = {};
    const existingCards = grid.querySelectorAll('.graph-card');
    existingCards.forEach(c => {
        const type = c.getAttribute('data-type') || c.id.replace('card-', '');
        cardMap[type] = c;
    });

    graphOrder.forEach(type => {
        if (cardMap[type]) {
            grid.appendChild(cardMap[type]);
        }
    });

    GRAPH_TYPES.sort((a, b) => {
        const idxA = graphOrder.indexOf(a);
        const idxB = graphOrder.indexOf(b);
        if (idxA === -1) return 1;
        if (idxB === -1) return -1;
        return idxA - idxB;
    });
}

/**
 * Real-time Heartbeat & Status Checking
 */
function getApiStatusUrl() {
    let basePath = window.location.pathname;
    basePath = basePath.replace(/\/index\.html$/, '');
    if (!basePath.endsWith('/')) {
        basePath += '/';
    }
    return `${basePath}api/status?_t=${Math.floor(Date.now() / 1000)}`;
}

async function checkHeartbeat() {
    const statusText = document.getElementById('status-text');
    const pulseDot = document.querySelector('.pulse-dot');
    const statusContainer = document.querySelector('.status-indicator');

    try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 5000);

        const response = await fetch(getApiStatusUrl(), {
            method: 'GET',
            cache: 'no-store',
            signal: controller.signal
        });
        clearTimeout(timeoutId);

        if (response.ok) {
            const data = await response.json();
            if (data && data.status === 'online') {
                if (statusText) statusText.textContent = 'Connected';
                if (pulseDot) pulseDot.classList.remove('disconnected', 'offline');
                if (statusContainer) statusContainer.classList.remove('offline');
                return true;
            }
        }
        throw new Error('Server non-online status');
    } catch (err) {
        if (statusText) statusText.textContent = 'Disconnected';
        if (pulseDot) pulseDot.classList.add('disconnected');
        if (statusContainer) statusContainer.classList.add('offline');
        return false;
    }
}

function startHeartbeat() {
    if (heartbeatTimer) clearInterval(heartbeatTimer);
    checkHeartbeat();
    heartbeatTimer = setInterval(checkHeartbeat, 15000);
}
