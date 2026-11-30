const $ = (selector) => document.querySelector(selector);
let toastTimer;
let showAllActivity = false;
let geminiConfigured = false;
let useBrowserVoiceFallback = false;
let liveSocket = null;
let liveStream = null;
let liveAudioContext = null;
let liveProcessor = null;
let liveUserItem = null;
let liveUserBubble = null;
let liveAssistantItem = null;
let liveAssistantBubble = null;
let liveOutputSources = [];
let liveNextOutputTime = 0;
const chatSessionId = (() => {
  try {
    let id = sessionStorage.getItem('lekhaloom-session-id');
    if (!id) { id = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2)); sessionStorage.setItem('lekhaloom-session-id', id); }
    return id;
  } catch { return 'demo-session'; }
})();
const money = (value) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(Number(value || 0));
const shortMoney = (value) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(Number(value || 0));
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]));

function toast(message) {
  const box = $('#toast'); box.textContent = message; box.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => box.classList.remove('show'), 3200);
}
function scrollToSection(id) { document.getElementById(id)?.scrollIntoView({ behavior:'smooth', block:'center' }); }
async function api(url, options = {}) {
  const response = await fetch(url, options);
  let data;
  try { data = await response.json(); } catch { data = { detail: `Server returned HTTP ${response.status}` }; }
  if (!response.ok) throw new Error(data.detail || 'Request failed');
  return data;
}
function addMessage(text, role = 'assistant', suggestions = []) {
  const item = document.createElement('div'); item.className = `message ${role}`;
  const avatar = role === 'assistant' ? '<div class="bubble-avatar">✳</div>' : '';
  const label = role === 'assistant' ? 'LEKHALOOM' : 'YOU';
  item.innerHTML = `${avatar}<div class="message-body"><div class="message-meta">${label} <span>· now</span></div><div class="bubble"></div></div>`;
  item.querySelector('.bubble').textContent = text;
  for (const [labelText, prompt] of suggestions) {
    const button = document.createElement('button'); button.textContent = `${labelText} ↗`; button.onclick = () => send(prompt);
    let wrap = item.querySelector('.suggestions');
    if (!wrap) { wrap = document.createElement('div'); wrap.className = 'suggestions'; item.querySelector('.message-body').append(wrap); }
    wrap.append(button);
  }
  $('#conversation').append(item); $('#conversation').scrollTop = $('#conversation').scrollHeight;
}

async function send(text = $('#chat-input').value) {
  text = String(text || '').trim(); if (!text) return;
  $('#chat-input').value = ''; addMessage(text, 'user'); $('#send').disabled = true;
  try {
    if (liveSocket?.readyState === WebSocket.OPEN) {
      liveSocket.send(JSON.stringify({ type:'text', text }));
      $('#voice-status').textContent = 'Sent through your live voice conversation';
      return;
    }
    const result = await api('/api/chat', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ message:text, session_id: chatSessionId }) });
    addMessage(result.answer, 'assistant');
    speak(result.answer);
    if (result.type === 'draft') { toast('Draft created; review its debit and credit lines before posting'); scrollToSection('drafts'); }
    if (result.type === 'drafts_list') scrollToSection('drafts');
    if (result.type === 'action') scrollToSection('followups');
  } catch (error) { addMessage(`I couldn't complete that request: ${error.message}`); toast(error.message); }
  finally { $('#send').disabled = false; loadAll(); }
}
function suggest(text) { send(text); }
$('#send').addEventListener('click', () => send());
$('#chat-input').addEventListener('keydown', (event) => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send(); } });

let recognition; let listening = false;
const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
function setupVoice() {
  const mic = $('#mic');
  if (SpeechRecognition) {
    recognition = new SpeechRecognition(); recognition.interimResults = true; recognition.continuous = false;
    recognition.onstart = () => { listening = true; mic.classList.add('listening'); $('#voice-status').textContent = 'Listening… speak now'; };
    recognition.onresult = (event) => {
      let finalText = '';
      for (let i = event.resultIndex; i < event.results.length; i++) if (event.results[i].isFinal) finalText += event.results[i][0].transcript;
      if (finalText.trim()) { $('#chat-input').value = finalText.trim(); $('#voice-status').textContent = `Heard: “${finalText.trim()}”`; recognition.stop(); send(finalText.trim()); }
    };
    recognition.onerror = (event) => { $('#voice-status').textContent = event.error === 'not-allowed' ? 'Allow microphone access in browser settings' : `Voice input: ${event.error}`; };
    recognition.onend = () => { listening = false; mic.classList.remove('listening'); if ($('#voice-status').textContent === 'Listening… speak now') $('#voice-status').textContent = 'Type or tap the mic to speak'; };
  }
  mic.addEventListener('click', () => {
    if (liveSocket) { stopGeminiLive(); return; }
    if (geminiConfigured && !useBrowserVoiceFallback) { startGeminiLive(); return; }
    if (!recognition) { $('#voice-status').textContent = 'Voice input is unavailable in this browser; typing still works'; return; }
    if (listening) { recognition.stop(); return; }
    window.speechSynthesis?.cancel(); recognition.lang = $('#voice-language').value;
    try { recognition.start(); } catch (error) { toast('Microphone could not start. Try again.'); }
  });
}

async function startGeminiLive() {
  try {
    liveStream = await navigator.mediaDevices.getUserMedia({ audio:{ channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true } });
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    liveSocket = new WebSocket(`${scheme}//${location.host}/ws/voice`); liveSocket.binaryType = 'arraybuffer';
    liveSocket.onopen = () => liveSocket.send(JSON.stringify({ type:'start', language:$('#voice-language').value, session_id: chatSessionId }));
    liveSocket.onmessage = async (event) => {
      if (typeof event.data !== 'string') { playGeminiPcm(event.data); return; }
      let payload; try { payload = JSON.parse(event.data); } catch { return; }
      if (payload.type === 'connecting') { $('#voice-status').textContent = `Connecting to ${payload.model}…`; return; }
      if (payload.type === 'ready') {
        try {
          liveAudioContext = new AudioContext(); await liveAudioContext.resume();
          const source = liveAudioContext.createMediaStreamSource(liveStream);
          liveProcessor = liveAudioContext.createScriptProcessor(4096,1,1);
          const silent = liveAudioContext.createGain(); silent.gain.value = 0;
          liveProcessor.onaudioprocess = (e) => {
            if (!liveSocket || liveSocket.readyState !== WebSocket.OPEN) return;
            const input = e.inputBuffer.getChannelData(0); const ratio = e.inputBuffer.sampleRate / 16000;
            const count = Math.floor(input.length / ratio); const pcm = new Int16Array(count);
            for (let i=0;i<count;i++) { const sample=Math.max(-1,Math.min(1,input[Math.floor(i*ratio)])); pcm[i]=sample<0?sample*0x8000:sample*0x7fff; }
            liveSocket.send(pcm.buffer);
          };
          source.connect(liveProcessor); liveProcessor.connect(silent); silent.connect(liveAudioContext.destination);
          $('#voice-status').textContent = `Gemini Live · ${payload.model} · listening`; $('#mic').classList.add('listening');
        } catch (error) { toast(`Could not start microphone audio: ${error.message}`); stopGeminiLive(); }
        return;
      }
      if (payload.type === 'error') {
        $('#voice-status').textContent = payload.message; toast(payload.message);
        useBrowserVoiceFallback = true; if (!SpeechRecognition) toast('Typing remains available.');
      }
      if (payload.type === 'interrupted') { stopGeminiPlayback(); liveAssistantBubble = null; liveAssistantItem = null; }
      if (payload.type === 'turn_complete') { liveUserBubble = null; liveUserItem = null; liveAssistantBubble = null; liveAssistantItem = null; }
      if (payload.type === 'transcript' && payload.text) {
        if (payload.role === 'user') { appendLiveUserText(payload.text); liveAssistantItem = null; liveAssistantBubble = null; }
        else { liveUserBubble = null; liveUserItem = null; appendLiveAssistantText(payload.text); }
      }
      if (payload.type === 'business_result') {
        const result=payload.result||{}; loadAll();
        if (result.type==='draft') { toast('Voice-created draft is ready for review; it has not been posted'); scrollToSection('drafts'); }
        if (result.type==='action') scrollToSection('followups');
      }
    };
    liveSocket.onerror = () => { $('#voice-status').textContent = 'Gemini Live connection failed. Check the API key/SDK; tap again for browser voice fallback.'; useBrowserVoiceFallback = true; };
    liveSocket.onclose = () => { cleanupGeminiAudio(); liveSocket=null; $('#mic').classList.remove('listening'); if (!useBrowserVoiceFallback) $('#voice-status').textContent = 'Live voice ended. Tap the mic to start again.'; };
  } catch (error) {
    cleanupGeminiAudio(); liveSocket=null; useBrowserVoiceFallback=true;
    $('#voice-status').textContent = `Microphone unavailable: ${error.message}`;
    toast('Microphone access failed. Allow microphone access, then try again.');
  }
}

function appendLiveUserText(text) {
  if (!liveUserBubble) {
    const item = document.createElement('div'); item.className = 'message user';
    item.innerHTML = '<div class="message-body"><div class="message-meta">YOU <span>· voice</span></div><div class="bubble"></div></div>';
    liveUserBubble = item.querySelector('.bubble'); liveUserItem = item; $('#conversation').append(item);
  }
  liveUserBubble.textContent += text; $('#conversation').scrollTop = $('#conversation').scrollHeight;
}

function appendLiveAssistantText(text) {
  if (!liveAssistantBubble) {
    const item=document.createElement('div'); item.className='message assistant';
    item.innerHTML='<div class="bubble-avatar">✳</div><div class="message-body"><div class="message-meta">LEKHALOOM <span>· live</span></div><div class="bubble"></div></div>';
    liveAssistantBubble=item.querySelector('.bubble'); liveAssistantItem=item; $('#conversation').append(item);
  }
  liveAssistantBubble.textContent += text; $('#conversation').scrollTop=$('#conversation').scrollHeight;
}

function playGeminiPcm(arrayBuffer) {
  if (!liveAudioContext) return;
  const samples=new Int16Array(arrayBuffer); const audio=liveAudioContext.createBuffer(1,samples.length,24000); const channel=audio.getChannelData(0);
  for(let i=0;i<samples.length;i++) channel[i]=samples[i]/32768;
  const source=liveAudioContext.createBufferSource(); source.buffer=audio; source.connect(liveAudioContext.destination);
  const when=Math.max(liveAudioContext.currentTime+0.015,liveNextOutputTime); liveNextOutputTime=when+audio.duration;
  liveOutputSources.push(source); source.onended=()=>{liveOutputSources=liveOutputSources.filter(x=>x!==source);}; source.start(when);
}
function stopGeminiPlayback() {
  for(const source of liveOutputSources) { try { source.stop(); } catch {} }
  liveOutputSources=[]; if(liveAudioContext) liveNextOutputTime=liveAudioContext.currentTime;
}
function cleanupGeminiAudio() {
  if(liveProcessor) { try { liveProcessor.disconnect(); } catch {} liveProcessor=null; }
  if(liveStream) { liveStream.getTracks().forEach(track=>track.stop()); liveStream=null; }
  stopGeminiPlayback();
  if(liveAudioContext) { const ctx=liveAudioContext; liveAudioContext=null; ctx.close().catch(()=>{}); }
  liveUserBubble=null; liveUserItem=null; liveAssistantBubble=null; liveAssistantItem=null;
}
function stopGeminiLive() {
  const socket=liveSocket; liveSocket=null; cleanupGeminiAudio(); $('#mic').classList.remove('listening');
  if(socket && socket.readyState===WebSocket.OPEN) { socket.send(JSON.stringify({type:'stop'})); socket.close(); }
  $('#voice-status').textContent='Live voice ended. Tap the mic to start again.';
}
function speak(text) {
  if (!('speechSynthesis' in window)) return;
  window.speechSynthesis.cancel(); const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = /[ऀ-ॿ]/.test(text) ? 'hi-IN' : 'en-IN'; utterance.rate = 1; window.speechSynthesis.speak(utterance);
}

async function loadAll() {
  try {
    const [summary, reconciliation, vouchers, balances, actions, audit, imports] = await Promise.all([
      api('/api/summary'), api('/api/reconciliation'), api('/api/vouchers'), api('/api/balances'), api('/api/actions'), api('/api/audit'), api('/api/imports')
    ]);
    $('#sales').textContent = shortMoney(summary.sales); $('#expenses').textContent = shortMoney(summary.expenses); $('#profit').textContent = shortMoney(summary.profit);
    $('#receivables').textContent = shortMoney(summary.receivables); $('#payables').textContent = shortMoney(summary.payables);
    $('#receivable-caption').textContent = `${shortMoney(summary.overdue_receivables)} overdue`;
    $('#payable-caption').textContent = `${shortMoney(summary.overdue_payables)} overdue`;
    $('#current-period').textContent = new Intl.DateTimeFormat('en-IN',{month:'long',year:'numeric'}).format(new Date());
    $('#current-date').textContent = new Intl.DateTimeFormat('en-IN',{day:'numeric',month:'short',year:'numeric'}).format(new Date());
    const issues = reconciliation.filter((row) => row.status !== 'Matched');
    $('#issue-count').textContent = issues.length; $('#issue-label').textContent = issues.length ? `${issues.length} GST exceptions` : 'All clear';
    renderReconciliation(reconciliation); renderActivity(vouchers); renderDrafts(vouchers.filter((row) => row.status === 'draft'));
    renderBalances(balances); renderActions(actions); renderAudit(audit); renderImports(imports);
  } catch (error) { toast(`Dashboard update failed: ${error.message}`); }
}

async function loadIntegrationStatus() {
  try {
    const data = await api('/api/integrations');
    geminiConfigured = Boolean(data.google.configured);
    const badge = $('#google-api-status');
    if (badge) {
      badge.textContent = data.google.configured ? `Gemini API · key set` : 'Gemini API · not configured';
      badge.title = data.google.configured ? `Gemini API key is configured. Text model: ${data.google.text_model}; invoice model: ${data.google.invoice_model}. A successful API request has not been checked here.` : 'Add GEMINI_API_KEY in .env to enable Gemini API features. No Google Cloud credits needed.';
    }
    const voiceStatus = $('#voice-status');
    if (voiceStatus) voiceStatus.title = `${data.voice_mode} Model: ${data.google.live_voice_model}.`;
  } catch { /* Core local demo remains usable if the status endpoint is unavailable. */ }
}

function renderReconciliation(rows) {
  const counts = { Matched:0, 'Books only':0, 'GSTR-2B only':0, Mismatch:0 };
  rows.forEach((row) => {
    if (row.status === 'Matched') counts.Matched++;
    else if (row.status === 'Books only') counts['Books only']++;
    else if (row.status === 'GSTR-2B only') counts['GSTR-2B only']++;
    else counts.Mismatch++;
  });
  $('#recon-stats').innerHTML = Object.entries(counts).map(([label,count]) => `<span class="stat-pill ${label === 'Matched' ? '' : 'issue'}">${count} ${label}</span>`).join('');
  $('#recon-table').innerHTML = rows.map((row) => {
    const statusClass = row.status === 'Matched' ? '' : row.status.includes('only') ? 'neutral' : 'issue';
    const booksTotal = ['books','manual'].includes(row.source) ? shortMoney(row.total) : '—';
    const gstTotal = row.gst_total == null ? '—' : shortMoney(row.gst_total);
    const difference = row.difference == null ? '—' : shortMoney(row.difference);
    const action = row.status === 'Matched' ? '' : `<button class="small-action" data-investigate-invoice="${esc(row.invoice_no)}">Investigate</button><button class="small-action" data-action-invoice="${esc(row.invoice_no)}">Draft supplier message</button>`;
    return `<tr><td>${esc(row.supplier || 'Unknown')}<span class="subcell">${esc(row.invoice_no || '—')} · ${esc(row.invoice_date || '')}</span></td><td>${booksTotal}</td><td>${gstTotal}</td><td class="${row.difference && Math.abs(row.difference)>1?'diff':''}">${difference}</td><td><span class="status-pill ${statusClass}">${esc(row.status)}</span>${action}</td></tr>`;
  }).join('') || '<tr><td colspan="5">Upload a purchase register and GSTR-2B CSV to compare invoice records.</td></tr>';
  document.querySelectorAll('[data-investigate-invoice]').forEach((button) => button.addEventListener('click', () => {
    scrollToSection('conversation');
    send(`Investigate mismatch for invoice ${button.dataset.investigateInvoice}`);
  }));
  document.querySelectorAll('[data-action-invoice]').forEach((button) => button.addEventListener('click', () => draftSupplierMessage(button.dataset.actionInvoice)));
}
async function draftSupplierMessage(invoiceNo) {
  try { const item = await api('/api/supplier-message',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({invoice_no:invoiceNo})}); toast(`Draft ready for ${item.supplier}; it has not been sent`); loadAll(); }
  catch (error) { toast(error.message); }
}

function renderActivity(rows) {
  const icons = {sale:'↗',credit_sale:'↗',expense:'↘',purchase:'▧',payment:'→',receipt:'↓'};
  const shown = showAllActivity ? rows : rows.slice(0,4);
  $('#activity-list').innerHTML = shown.map((row) => {
    const journalText = row.journal?.length ? row.journal.map((line) => `${esc(line.account)} Dr ${shortMoney(line.debit)} / Cr ${shortMoney(line.credit)}`).join(' · ') : 'Not posted yet';
    return `<div class="activity-row"><div class="activity-icon ${row.kind==='expense'?'expense':row.kind==='payment'?'payment':''}">${icons[row.kind]||'•'}</div><div class="activity-main"><div class="activity-name">${esc(row.party)} · ${esc(row.kind.replace('_',' '))}</div><div class="activity-date">${esc(row.description)} · ${esc(row.date)}</div><div class="draft-journal">${journalText}</div></div><div><div class="activity-amount">${shortMoney(row.amount)}</div><div class="activity-status">${esc(row.status)}</div></div></div>`;
  }).join('') || '<div class="empty-state">No entries yet.</div>';
  const button = document.querySelector('.activity-heading .text-button'); if (button) button.innerHTML = showAllActivity ? 'Show recent <span>↑</span>' : 'View all <span>→</span>';
}
function loadVouchers() { showAllActivity = !showAllActivity; loadAll(); }
async function exportLedger() {
  try {
    const rows=await api('/api/vouchers'); const fields=['date','party','kind','amount','status','invoice_no','description'];
    const quote=(value)=>`"${String(value??'').replace(/"/g,'""')}"`;
    const csv=[fields.join(','),...rows.map((row)=>fields.map((field)=>quote(row[field])).join(','))].join('\r\n');
    const link=document.createElement('a'); link.href=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'})); link.download='lekhaloom-ledger.csv'; link.click(); URL.revokeObjectURL(link.href); toast('Ledger CSV downloaded');
  } catch(error) { toast(`Export failed: ${error.message}`); }
}

function renderDrafts(rows) {
  $('#draft-count').textContent = `${rows.length} pending`;
  $('#draft-list').innerHTML = rows.length ? rows.map((row) => {
    const lines = row.journal?.length ? row.journal.map((line) => `${esc(line.account)}: Dr ${shortMoney(line.debit)} / Cr ${shortMoney(line.credit)}`).join(' · ') : 'Balanced two-line voucher';
    const hasGst = row.kind === 'purchase' && (row.taxable != null || row.tax != null);
    const gstFields = hasGst
      ? `<label>Taxable<input type="number" min="0" step="0.01" data-taxable="${esc(row.id)}" value="${row.taxable ?? 0}"></label><label>GST<input type="number" min="0" step="0.01" data-tax="${esc(row.id)}" value="${row.tax ?? 0}"></label>`
      : '';
    return `<div class="draft-row"><div class="draft-description"><div class="draft-title">${esc(row.kind.replace('_',' '))}${row.invoice_no?` · ${esc(row.invoice_no)}`:''}</div><div class="draft-edit-fields ${hasGst ? 'with-gst' : ''}"><label>Party<input data-party="${esc(row.id)}" value="${esc(row.party)}"></label>${gstFields}<label>${hasGst ? 'Total' : 'Amount'}<input type="number" min="0.01" step="0.01" data-amount="${esc(row.id)}" value="${row.amount}"></label><label>Date<input type="date" data-date="${esc(row.id)}" value="${esc(row.date)}"></label></div><input class="draft-desc-input" data-desc="${esc(row.id)}" value="${esc(row.description)}" aria-label="Description"><div class="draft-journal">${lines}</div></div><button class="small-action" data-save-draft="${esc(row.id)}">Save edits</button><button class="approve" data-approve="${esc(row.id)}">Approve</button><button class="reject" data-reject="${esc(row.id)}">Reject</button></div>`;
  }).join('') : '<div class="empty-state">No drafts waiting for review. Record a transaction or upload an invoice TXT above.</div>';
  document.querySelectorAll('[data-approve]').forEach((button) => button.addEventListener('click', () => decide(button.dataset.approve,true)));
  document.querySelectorAll('[data-reject]').forEach((button) => button.addEventListener('click', () => decide(button.dataset.reject,false)));
  document.querySelectorAll('[data-save-draft]').forEach((button) => button.addEventListener('click', () => saveDraft(button.dataset.saveDraft)));
}
async function saveDraft(id) {
  const taxableEl = document.querySelector(`[data-taxable="${id}"]`);
  const taxEl = document.querySelector(`[data-tax="${id}"]`);
  const payload = {
    party: document.querySelector(`[data-party="${id}"]`).value.trim(),
    amount: Number(document.querySelector(`[data-amount="${id}"]`).value),
    date: document.querySelector(`[data-date="${id}"]`).value,
    description: document.querySelector(`[data-desc="${id}"]`).value.trim() || 'Transaction draft',
  };
  if (taxableEl) payload.taxable = Number(taxableEl.value || 0);
  if (taxEl) payload.tax = Number(taxEl.value || 0);
  try { await api(`/api/vouchers/${encodeURIComponent(id)}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}); toast('Draft changes saved'); await loadAll(); }
  catch(error) { toast(error.message); }
}
async function decide(id, approved) {
  try { const result = await api(`/api/vouchers/${encodeURIComponent(id)}/approve`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({approved})}); toast(result.status === 'posted' ? 'Balanced voucher approved and posted' : 'Draft rejected; it remains in the audit history'); await loadAll(); }
  catch (error) { toast(error.message); }
}

function renderBalances(data) {
  $('#ar-total').textContent = shortMoney(data.receivables.total); $('#ap-total').textContent = shortMoney(data.payables.total);
  const rows = (items) => items.length ? items.map((row) => `<div class="balance-row"><div><div class="balance-party">${esc(row.party)} · ${esc(row.invoice_no)}</div><div class="balance-meta">Due ${row.due_date ? esc(row.due_date) : 'date not provided'} · Paid ${shortMoney(row.paid)} of ${shortMoney(row.total)}</div></div><div class="balance-amount">${shortMoney(row.outstanding)}<span class="balance-status ${row.overdue_days?'overdue':''}">${esc(row.status)}${row.overdue_days?` · ${row.overdue_days} days`:''}</span></div></div>`).join('') : '<div class="empty-state">No open invoices.</div>';
  $('#ar-table').innerHTML = rows(data.receivables.open); $('#ap-table').innerHTML = rows(data.payables.open);
}
function renderActions(items) {
  $('#followup-list').innerHTML = items.length ? items.map((item) => {
    let body = item.body; try { const details = JSON.parse(item.details || '{}'); } catch { /* old records need no metadata */ }
    return `<div class="action-row"><div class="action-head"><span>${esc(item.supplier || 'Supplier')} · ${esc(item.invoice_no || '')}</span><span class="status-pill ${item.status==='draft'?'review':''}">${esc(item.status)}</span></div><div class="action-body">${esc(body)}</div><div class="action-buttons"><button data-copy="${esc(item.id)}">Copy message</button>${item.status==='draft'?`<button data-reviewed="${esc(item.id)}">Mark reviewed</button><button data-dismiss="${esc(item.id)}">Dismiss</button>`:''}</div></div>`;
  }).join('') : '<div class="empty-state">No follow-up drafts. Use “Draft supplier message” beside an unresolved invoice.</div>';
  document.querySelectorAll('[data-copy]').forEach((button) => button.addEventListener('click', () => copyMessage(items,button.dataset.copy)));
  document.querySelectorAll('[data-reviewed]').forEach((button) => button.addEventListener('click', () => updateAction(button.dataset.reviewed,'reviewed')));
  document.querySelectorAll('[data-dismiss]').forEach((button) => button.addEventListener('click', () => updateAction(button.dataset.dismiss,'dismissed')));
}
async function copyMessage(items,id) { const item=items.find((entry)=>entry.id===id); try { await navigator.clipboard.writeText(item.body); toast('Message copied. LekhaLoom did not send it.'); } catch { toast('Clipboard access unavailable; select and copy the draft text manually.'); } }
async function updateAction(id,status) { try { await api(`/api/actions/${encodeURIComponent(id)}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status})}); loadAll(); } catch(error) { toast(error.message); } }
function formatAuditDetails(raw) {
  try {
    const d = JSON.parse(raw || '{}');
    const parts = [];
    if (d.source) parts.push(d.source === 'books' ? 'Purchase register' : d.source === 'gstr2b' ? 'GSTR-2B' : d.source);
    if (d.rows != null) parts.push(`${d.rows} rows`);
    if (d.restored_rows != null) parts.push(`restored ${d.restored_rows} rows`);
    if (d.supplier) parts.push(d.supplier);
    if (d.party) parts.push(d.party);
    if (d.invoice_no) parts.push(d.invoice_no);
    if (d.amount != null) parts.push(shortMoney(d.amount));
    return parts.join(' · ');
  } catch { return ''; }
}
function renderAudit(events) {
  const names={csv_import:'CSV imported',csv_import_undone:'CSV import undone',draft_created:'Voucher draft created',draft_edited:'Draft edited',voucher_posted:'Voucher approved and posted',voucher_rejected:'Voucher rejected',invoice_draft_created:'Invoice purchase draft created',supplier_message_drafted:'Supplier clarification drafted',supplier_message_reviewed:'Supplier draft reviewed',supplier_message_dismissed:'Supplier draft dismissed',demo_reset:'Demo workspace reset'};
  $('#audit-list').innerHTML=events.length?events.slice(0,8).map((event)=>{const detail=formatAuditDetails(event.details);return `<div class="audit-row"><span>${esc(names[event.event]||event.event)}${detail?`<span class="audit-detail">${esc(detail)}</span>`:''}</span><time>${esc(event.created_at)}</time></div>`;}).join(''):'<div class="empty-state">No changes recorded yet.</div>';
}
function renderImports(imports) {
  $('#import-undo').innerHTML=imports.length?`<div class="import-undo-list">${imports.map((item)=>`<span>${item.source==='books'?'Purchase register':'GSTR-2B'}: ${item.imported_rows} rows${item.filename?` from ${esc(item.filename)}`:''} · ${esc(item.created_at)}</span><button class="small-action" data-undo-import="${esc(item.id)}">Undo this import</button>`).join('')}</div>`:'';
  document.querySelectorAll('[data-undo-import]').forEach((button)=>button.addEventListener('click',()=>undoImport(button.dataset.undoImport)));
}
async function undoImport(id) {
  if(!window.confirm('Restore the records from immediately before this CSV upload?')) return;
  try { const result=await api(`/api/imports/${encodeURIComponent(id)}/restore`,{method:'POST'}); toast(`Restored the previous ${result.source} records`); await loadAll(); }
  catch(error) { toast(error.message); }
}

async function createInvoiceDraft() {
  const payload={supplier:$('#inv-supplier').value.trim(),invoice_no:$('#inv-number').value.trim(),gstin:$('#inv-gstin').value.trim()||null,invoice_date:$('#inv-date').value||null,due_date:$('#inv-due').value||null,taxable:Number($('#inv-taxable').value||0),tax:Number($('#inv-tax').value||0),total:Number($('#inv-total').value||0)};
  try { const item=await api('/api/invoice/draft',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}); $('#invoice-review').hidden=true; addMessage(`Purchase draft for ${item.invoice_no} from ${item.party} is ready for approval. It has not been posted.`); toast('Invoice is now a reviewable purchase draft'); await loadAll(); scrollToSection('drafts'); }
  catch(error) { toast(error.message); }
}
function updateInvoiceReviewWarnings(serverResult = null) {
  const fields = {
    supplier: $('#inv-supplier'), invoice_no: $('#inv-number'), gstin: $('#inv-gstin'),
    invoice_date: $('#inv-date'), taxable: $('#inv-taxable'), tax: $('#inv-tax'), total: $('#inv-total'),
  };
  Object.values(fields).forEach((el) => el.classList.remove('field-missing', 'field-uncertain'));
  const missing = [];
  for (const [key, label] of [['supplier','Supplier'],['invoice_no','Invoice no.'],['gstin','GSTIN'],['invoice_date','Invoice date'],['taxable','Taxable value'],['tax','GST amount'],['total','Invoice total']]) {
    if (!String(fields[key].value || '').trim()) { fields[key].classList.add('field-missing'); missing.push(label); }
  }
  const gstinVal = fields.gstin.value.trim().toUpperCase();
  const badGstin = Boolean(gstinVal && !/^\d{2}[A-Z]{5}\d{4}[A-Z]\dZ[A-Z\d]$/.test(gstinVal));
  if (badGstin) fields.gstin.classList.add('field-uncertain');
  const taxableVal = fields.taxable.value === '' ? null : Number(fields.taxable.value);
  const taxVal = fields.tax.value === '' ? null : Number(fields.tax.value);
  const totalVal = fields.total.value === '' ? null : Number(fields.total.value);
  let arithmeticIssue = '';
  if (taxableVal != null && taxVal != null && totalVal != null) {
    const sum = Math.round((taxableVal + taxVal) * 100) / 100;
    const diff = Math.round((sum - totalVal) * 100) / 100;
    if (Math.abs(diff) > 1) {
      ['taxable', 'tax', 'total'].forEach((k) => fields[k].classList.add('field-uncertain'));
      arithmeticIssue = `Arithmetic mismatch: Taxable (${money(taxableVal)}) + GST (${money(taxVal)}) = ${money(sum)}, but Invoice total is ${money(totalVal)} (diff ${money(diff)}).`;
    }
  }
  const alertBox = $('#invoice-review-alert');
  const notes = [];
  if (serverResult?.note) notes.push(serverResult.note);
  if (missing.length) notes.push(`Missing fields to verify: ${missing.join(', ')}.`);
  if (badGstin) notes.push('GSTIN format looks invalid (expected 15 characters).');
  if (arithmeticIssue) notes.push(arithmeticIssue);
  if (notes.length) {
    alertBox.textContent = notes.join(' ');
    alertBox.className = `invoice-review-alert ${arithmeticIssue || badGstin ? 'error' : ''}`;
    alertBox.hidden = false;
  } else {
    alertBox.hidden = true;
  }
}

function fillInvoiceReview(extracted, result = null) {
  $('#inv-supplier').value=extracted.supplier||''; $('#inv-number').value=extracted.invoice_no||''; $('#inv-gstin').value=extracted.gstin||'';
  $('#inv-date').value=extracted.invoice_date||''; $('#inv-due').value=extracted.due_date||'';
  $('#inv-taxable').value=extracted.taxable??''; $('#inv-tax').value=extracted.tax??''; $('#inv-total').value=extracted.total??'';
  updateInvoiceReviewWarnings(result);
  $('#invoice-review').hidden=false; $('#invoice-review').scrollIntoView({behavior:'smooth',block:'nearest'});
}
function cancelInvoiceReview() { $('#invoice-review').hidden=true; }
['#inv-supplier','#inv-number','#inv-gstin','#inv-date','#inv-taxable','#inv-tax','#inv-total'].forEach((sel)=>{
  $(sel)?.addEventListener('input',()=>updateInvoiceReviewWarnings());
});

function showReconWarning(message = '') {
  const box = $('#recon-warning');
  if (!box) return;
  if (!message) { box.hidden = true; box.innerHTML = ''; return; }
  box.innerHTML = `<span>⚠ ${esc(message)}</span><button type="button" aria-label="Dismiss warning" onclick="showReconWarning('')">✕</button>`;
  box.hidden = false;
}

async function resetDemo() {
  if (!window.confirm('Reset the demo workspace back to the initial synthetic sample records?')) return;
  try {
    const res = await api('/api/demo/reset', { method: 'POST' });
    showReconWarning('');
    cancelInvoiceReview();
    await loadAll();
    toast(res.message);
  } catch (error) { toast(`Reset failed: ${error.message}`); }
}

document.querySelectorAll('.upload-button input').forEach((input) => input.addEventListener('change', async () => {
  if (!input.files.length) return;
  const file=input.files[0]; const form=new FormData(); form.append('file',file);
  const label=input.dataset.invoice?'Extracting invoice fields…':`Validating ${input.dataset.source} CSV…`; toast(label);
  try {
    if (input.dataset.invoice) {
      const result=await api('/api/invoice',{method:'POST',body:form}); fillInvoiceReview(result.extracted, result);
      addMessage(result.ready?`${result.source || 'Invoice extraction'} found candidate fields. ${result.arithmetic_ok === false ? 'The locally checked taxable value plus GST does not match the total. Please correct the numbers.' : ''} Review and correct every field before creating a draft.`:'I could not identify the supplier, invoice number and total. Fill in the missing fields before saving a draft.');
    } else {
      const result=await api(`/api/upload/${input.dataset.source}`,{method:'POST',body:form});
      showReconWarning('');
      await loadAll();
      toast(`${result.message}. Reconciliation, balances, and dashboard refreshed.`);
    }
  } catch(error) {
    if (!input.dataset.invoice) showReconWarning(error.message);
    toast(`Upload not applied: ${error.message}`);
  }
  finally { input.value=''; }
}));

setupVoice(); loadAll(); loadIntegrationStatus();
