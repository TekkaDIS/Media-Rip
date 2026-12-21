'use strict';
const byId = id => document.getElementById(id);
const dialog = byId('editor');
const form = byId('change');
const labels = {create:'Create invitation', reset:'Reset password', remove:'Remove',
  disconnect:'End session', enable:'Enable', disable:'Disable'};
const messages = {create:'Invitation created', reset:'Password changed', remove:'Invitation removed',
  disconnect:'Session ended', enable:'Invitation enabled', disable:'Invitation disabled'};
let records, selection, busy = false, sessions = false;

function node(tag, text = '', style = '') {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = style;
  return element;
}
function time(value) {
  return value ? new Date(value).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}) : 'Never';
}
function card(row) {
  const item = node('article');
  const status = row.expired ? 'Expired' : row.enabled ? 'Active' : 'Disabled';
  const person = node('div', '', 'person');
  person.append(node('h3', row.name), node('span', status, 'badge' + (status === 'Active' ? ' active' : '')));
  const facts = node('dl');
  const values = sessions ? [['Signed in',time(row.started)],['Session ends by',time(row.ends)]] :
    [['Created',time(row.created)],['Last login',time(row.last_login)],
     ['Expires (UTC)',row.expiry || 'No expiry'],['Session',row.started ? 'Signed in' : 'Signed out']];
  for (const [title, text] of values) {
    const block = node('div');
    block.append(node('dt',title), node('dd',text));
    facts.append(block);
  }
  item.append(person, facts);
  if (row.id) {
    const actions = node('div','','actions');
    const options = sessions ? [] : ['reset',row.enabled ? 'disable' : 'enable'];
    if (row.started) options.push('disconnect');
    if (!sessions) options.push('remove');
    for (const action of options) {
      const button = node('button', labels[action], action === 'remove' ? 'danger' : '');
      button.onclick = () => edit(action,row);
      actions.append(button);
    }
    item.append(actions);
  }
  return item;
}
function render() {
  const active = [{name:'You · Owner', enabled:true, ...records.owner}, ...records.friends.filter(f => f.started)];
  for (const [id,count] of [['friends',records.friends.length],['sessions',active.length]]) {
    const tab = byId(id);
    tab.setAttribute('aria-pressed',String(sessions === (id === 'sessions')));
    tab.querySelector('span').textContent = count;
  }
  const list = byId('list');
  list.replaceChildren(...(sessions ? active : records.friends).map(card));
  if (!list.children.length) {
    const empty = node('article');
    empty.id = 'empty';
    empty.append(node('h2','No invitations yet'),node('p','Create an invitation to give a friend private access.'));
    list.append(empty);
  }
  byId('hint').textContent = sessions ? 'Refresh to check active sessions. Signing in again replaces the previous session.' :
    'Times are local. Invitations expire at the end of the selected day in UTC.';
}
function edit(action,row = {}) {
  if (busy) return;
  form.reset();
  selection = {action,row};
  for (const [id, visible] of [['person',action === 'create'],['credentials',['create','reset'].includes(action)],
    ['reauth',['reset','remove'].includes(action)]]) {
    byId(id).hidden = !visible;
    byId(id).querySelectorAll('input,select').forEach(field => field.disabled = !visible);
  }
  byId('title').textContent = byId('save').textContent = labels[action];
  byId('expiry').min = new Date().toISOString().slice(0,10);
  byId('detail').textContent = {
    create:'Give one friend access. Expiry dates include the whole day in UTC.',
    reset:'Change the password for ' + row.name + ' and end their session?',
    remove:'Permanently delete ' + row.name + ' and end their session? This cannot be undone.',
    disable:'Block ' + row.name + ' and end their session?',
    enable:'Restore access for ' + row.name + '? An expired invitation stays expired.',
    disconnect:'Sign out ' + row.name + '? Their password will still work.'
  }[action];
  byId('warning').textContent = byId('clipboard').textContent = '';
  dialog.showModal();
  dialog.scrollTop = 0;
}
byId('generate').onclick = () => {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
  const name = (selection.row.name || byId('nickname').value.trim()).toLowerCase();
  let candidate;
  do {
    const random = crypto.getRandomValues(new Uint8Array(24));
    candidate = Array.from(random,n => alphabet[n & 63]).join('');
  } while (/password|letmein|qwerty|123456|abcdef|mediarip|(.{1,12})\1{2,}/i.test(candidate)
    || !/[A-Z]/.test(candidate) || !/[a-z]/.test(candidate) || !/[0-9]/.test(candidate)
    || new Set(candidate.toLowerCase()).size < 9 || (name.length >= 4 && candidate.toLowerCase().includes(name)));
  byId('password').value = byId('confirm').value = candidate;
  byId('clipboard').textContent = 'Generated and confirmed. Copy before saving.';
};
byId('password').oninput = () => { byId('clipboard').textContent = ''; };
byId('copy').onclick = async () => {
  if (!byId('password').reportValidity()) return;
  try {
    await navigator.clipboard.writeText(byId('password').value);
    byId('clipboard').textContent = 'Copied. Share privately after saving.';
  } catch {
    byId('clipboard').textContent = 'Clipboard unavailable. Enter a password from your password manager.';
  }
};
async function load(data) {
  if (busy) return;
  busy = true;
  const notice = byId('notice');
  notice.textContent = data ? '' : 'Refreshing…';
  byId('warning').textContent = '';
  for (const button of document.querySelectorAll('button')) button.disabled = true;
  form.querySelectorAll('input,select').forEach(field => field.disabled = true);
  try {
    const response = await fetch('/admin/invitations', data ? {method:'POST',
      headers:{'Content-Type':'application/json','X-MediaRip-Admin':'1'},body:JSON.stringify(data)} : {});
    if (response.status === 401) return location.replace('/admin');
    const result = await response.json();
    if (!response.ok) throw new Error(result.error.message);
    records = result;
    if (data) {
      form.reset();
      dialog.close();
      if (data.action === 'create') sessions = false;
    }
    render();
    notice.textContent = data ? messages[data.action] + ' · ' + (data.name || selection.row.name) : '';
  } catch (err) {
    const message = err.constructor === Error ? err.message : 'Connection interrupted. Refresh the list to check changes.';
    (dialog.open ? byId('warning') : notice).textContent = message;
    if (!records) byId('list').replaceChildren();
  } finally {
    busy = false;
    byId('owner').value = '';
    for (const button of document.querySelectorAll('button')) button.disabled = false;
    byId('new').disabled = !records;
    form.querySelectorAll('input,select').forEach(field => field.disabled = !!field.closest('[hidden]'));
  }
}
form.onsubmit = event => {
  event.preventDefault();
  const {action,row} = selection;
  const data = action === 'create' ? {action, name:byId('nickname').value.trim(), expiry:byId('expiry').value,
    enabled:byId('enabled').value === 'yes'} : {action,id:row.id,revision:row.revision,confirmed:true};
  if (!byId('credentials').hidden) {
    data.password = byId('password').value;
    data.confirmation = byId('confirm').value;
  }
  if (!byId('reauth').hidden) data.ownerPassword = byId('owner').value;
  load(data);
};
dialog.onclose = () => { form.reset(); selection = null; };
dialog.oncancel = event => { if (busy) event.preventDefault(); };
byId('cancel').onclick = () => dialog.close();
byId('new').onclick = () => edit('create');
byId('refresh').onclick = () => load();
byId('friends').onclick = () => { sessions = false; render(); };
byId('sessions').onclick = () => { sessions = true; render(); };
window.onpagehide = () => { form.reset(); dialog.close(); byId('list').replaceChildren(); };
window.onpageshow = event => { if (event.persisted) location.reload(); };
load();
