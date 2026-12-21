'use strict'

const $ = selector => document.querySelector(selector)
const input = $('#lookup input')
const results = $('#results')
const message = $('#message')
const bundle = $('#bundle')
let session
let selections = []
let inputVersion = 0

$('#help-button').onclick = () => $('dialog[aria-labelledby=instructions]').showModal()
$('#close-help').onclick = () => $('dialog[aria-labelledby=instructions]').close()

function notify(node, text, failed = false) {
  node.classList.toggle('failed', failed)
  node.textContent = text
}

async function readJSON(path, signal, timeout, options = {}) {
  const request = new AbortController()
  const cancel = () => request.abort()
  const timer = setTimeout(cancel, timeout)
  signal.addEventListener('abort', cancel, { once: true })
  try {
    const response = await fetch(path, { ...options, signal: request.signal })
    const data = await response.json()
    if (!response.ok) {
      throw new Error(data?.error?.message || 'Request failed. Please try again.')
    }
    return data
  } catch (error) {
    if (request.signal.aborted) throw new Error('The request timed out. Please try again.')
    if (error instanceof TypeError || error instanceof SyntaxError) {
      throw new Error('Could not reach MediaRip. Check your connection and try again.')
    }
    throw error
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', cancel)
  }
}

// One request per URL within a lookup. Reserve the first slots for visible previews.
function metadataQueue(signal) {
  const cache = new Map()
  const queue = []
  // Leave a probe available for another invitation on the two-probe free instance.
  const concurrency = $('#lookup').hasAttribute('data-friends') ? 1 : 3
  let pending = 0

  function run() {
    while (pending < concurrency && queue.length && !signal.aborted) {
      const { url, resolve } = queue.shift()
      pending++
      readJSON('/metadata?url=' + encodeURIComponent(url), signal, 12000)
        .catch(() => ({}))
        .then(resolve)
        .finally(() => {
          pending--
          run()
        })
    }
  }

  return function getMetadata(url) {
    if (!cache.has(url)) {
      cache.set(url, new Promise(resolve => {
        queue.push({ url, resolve })
        run()
      }))
    }
    return cache.get(url)
  }
}

const positive = value => Number.isFinite(value) && value > 0

function durationText(seconds) {
  if (!positive(seconds)) return null
  if (seconds < 1) return '<1 s'
  const total = Math.round(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor(total / 60) % 60
  const pad = n => String(n).padStart(2, '0')
  return (hours ? hours + ':' + pad(minutes) : minutes) + ':' + pad(total % 60)
}

function sizeText(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes <= 0) return null
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  const i = Math.min(Math.floor(Math.log10(bytes) / 3), units.length - 1)
  return Number((bytes / 1000 ** i).toFixed(2)) + ' ' + units[i]
}

function bitrateText(rate) {
  return positive(rate) ? rate / 1000000 + ' Mbps' : null
}

function qualityText(width, height) {
  // Exact pixel tiers work in either orientation without assuming a scan mode.
  const key = Math.max(width, height) + 'x' + Math.min(width, height)
  return {
    '1280x720': 'HD', '1920x1080': 'Full HD',
    '3840x2160': '4K UHD', '7680x4320': '8K UHD'
  }[key]
}

function optionText(variant, index) {
  const { width, height, bitrate, info } = variant
  const pixels = positive(width) && positive(height) ? width + ' × ' + height : null
  return [
    pixels || 'Version ' + (index + 1),
    qualityText(width, height),
    bitrateText(bitrate),
    info ? sizeText(info.bytes) || 'Size unavailable' : 'Loading size…'
  ].filter(Boolean).join(' · ')
}

function detailsView(dl, video) {
  function field(label) {
    const group = document.createElement('div')
    const dt = document.createElement('dt')
    const dd = document.createElement('dd')
    dt.textContent = label
    group.append(dt, dd)
    dl.append(group)
    return dd
  }

  function show(dd, value, pending = false) {
    dd.textContent = value || (pending ? 'Loading…' : 'Unavailable')
    dd.classList.toggle('missing', !value)
  }

  const dimensions = field(video ? 'Resolution' : 'Dimensions')
  const quality = video && field('Quality')
  const duration = video && field('Duration')
  const format = field('Format')
  const size = field('File size')
  const bitrate = video && field('Listed bitrate')
  if (video) bitrate.title = 'Nominal bitrate listed for this video variant'

  return function render(variant, pending) {
    const { width, height, info } = variant
    const known = positive(width) && positive(height)
    show(dimensions, known && width + ' × ' + height + ' px', pending)
    if (video) {
      show(quality, known && qualityText(width, height), pending && !known)
      show(duration, durationText(variant.duration), pending)
      show(bitrate, bitrateText(variant.bitrate))
    }
    // A decoded /stream response has already passed server-side MP4 validation.
    show(format, info?.format || (video && variant.decoded ? 'MP4' : null), !info)
    const formatted = sizeText(info?.bytes)
    show(size, formatted, !info)
    if (formatted) {
      size.dataset.bytes = info.bytes
      size.title = info.bytes.toLocaleString() + ' bytes'
    } else {
      delete size.dataset.bytes
      size.removeAttribute('title')
    }
  }
}

// Native download navigation streams to the browser. A JSON failure can be
// surfaced in the card without replacing the page or buffering a file in JS.
let downloadId = 0
function downloadTarget(control, feedback, isCurrent) {
  const frame = document.createElement('iframe')
  frame.name = 'transfer-' + ++downloadId
  frame.hidden = true
  frame.title = 'Download status'
  const remove = () => frame.remove()
  frame.onload = () => {
    if (frame.contentWindow.location.href === 'about:blank') return
    let error
    try {
      error = JSON.parse(frame.contentDocument.body.textContent)?.error?.message
    } catch {}
    if (isCurrent()) notify(feedback, error || 'Download failed. Try again.', true)
    remove()
  }
  document.body.append(frame)
  control.target = frame.name
  // Successful attachments do not fire a load event. Leave time for slow transfers.
  setTimeout(remove, 15 * 60 * 1000)
  notify(feedback, 'Download requested. Check your browser’s downloads for progress.')
}

function previewElement(video, variant, status, update, resume, signal) {
  const preview = document.createElement(video ? 'video' : 'img')
  let pending = true
  function refresh() {
    if (signal.aborted) return
    const w = video ? preview.videoWidth : preview.naturalWidth
    const h = video ? preview.videoHeight : preview.naturalHeight
    if (w && h) {
      variant.width = w
      variant.height = h
      variant.decoded = true
    }
    if (video && positive(preview.duration)) variant.duration = preview.duration
    update(pending)
  }

  const timeout = setTimeout(() => {
    pending = false
    refresh()
    if (status.textContent) notify(status, 'Preview is taking longer than expected. You can still try downloading.')
  }, 15000)

  function settled() {
    clearTimeout(timeout)
    pending = false
    refresh()
  }

  function failed() {
    if (signal.aborted) return
    settled()
    notify(status, 'Preview unavailable. Try another quality, download the file or open the original.', true)
  }

  const on = (name, handler) => preview.addEventListener(name, handler, { signal })
  notify(status, video ? 'Loading video…' : 'Loading image…')
  if (video) {
    preview.controls = true
    preview.playsInline = true
    preview.preload = 'metadata'
    preview.muted = resume.muted
    preview.volume = resume.volume
    const loading = () => { if (!preview.error) notify(status, 'Buffering video…') }
    const ready = () => { if (!preview.error) notify(status, '') }
    on('waiting', loading)
    on('seeking', loading)
    on('playing', ready)
    on('canplay', ready)
    on('seeked', ready)
    on('durationchange', refresh)
    on('error', failed)
    on('loadedmetadata', () => {
      settled()
      ready()
      if (resume.time > 0 && preview.duration > resume.time) {
        try { preview.currentTime = resume.time } catch {}
      }
      if (resume.playing) {
        preview.play().catch(() => {
          if (!signal.aborted && !preview.error) notify(status, 'Press play to resume.')
        })
      }
    })
    preview.src = '/stream?url=' + encodeURIComponent(variant.ref || variant.url)
  } else {
    preview.alt = 'Post image'
    on('load', () => {
      settled()
      notify(status, '')
    })
    on('error', () => {
      if (preview.src === variant.url) {
        preview.src = '/image?url=' + encodeURIComponent(variant.ref || variant.url)
      } else failed()
    })
    preview.src = variant.ref ? '/image?url=' + variant.ref : variant.url
  }

  signal.addEventListener('abort', () => {
    clearTimeout(timeout)
    if (video) preview.pause()
    preview.removeAttribute('src')
    if (video) preview.load()
    preview.remove()
  }, { once: true })
  return preview
}

function renderCard(item, total, getMetadata, signal) {
  const variants = item.variants
  const video = item.type === 'video' || item.type === 'animated'
  const card = $('#card').content.firstElementChild.cloneNode(true)
  const type = item.type === 'animated' ? 'Animation' : video ? 'Video' : 'Image'
  const title = type + (total > 1 ? ' ' + item.index : '')
  const status = card.querySelector('.playback')
  const feedback = card.querySelector('.feedback')
  const save = card.querySelector('.save')
  const original = card.querySelector('.original')
  const copy = card.querySelector('.copy')
  const select = card.querySelector('select')
  const details = detailsView(card.querySelector('dl'), video)
  card.setAttribute('aria-label', title)
  card.querySelector('h3 span').textContent = title
  card.querySelector('h3 use').setAttribute('href', video ? '#film' : '#photo')
  save.querySelector('span').textContent = video ? 'Download MP4' : 'Download image'
  save.setAttribute('aria-label', 'Download ' + title.toLowerCase() + (video ? ' as MP4' : ''))
  copy.setAttribute('aria-label', 'Copy link to ' + title.toLowerCase())
  original.setAttribute('aria-label', 'Open original ' + title.toLowerCase())
  const multiple = video && variants.length > 1
  if (multiple) {
    select.parentElement.hidden = false
    select.setAttribute('aria-label', 'Video quality for ' + title.toLowerCase())
    variants.forEach((variant, i) => select.add(new Option(optionText(variant, i), i)))
    select.onchange = () => choose(select.selectedIndex)
  } else {
    select.parentElement.remove()
  }

  let preview, active, current
  let pending = true
  let resume = { time: 0, playing: false, muted: false, volume: 1 }

  function update(index) {
    if (multiple) select.options[index].textContent = optionText(variants[index], index)
    if (current === index) details(variants[index], pending)
  }

  function loadHeaders(index) {
    const variant = variants[index]
    getMetadata(variant.ref || variant.url).then(info => {
      if (signal.aborted) return
      variant.info = info || {}
      update(index)
    })
  }

  function choose(index) {
    if (preview && video && preview.readyState >= 1) {
      resume = {
        time: preview.ended ? 0 : preview.currentTime,
        playing: !preview.paused,
        muted: preview.muted,
        volume: preview.volume
      }
    }
    active?.abort()
    active = new AbortController()
    current = index
    pending = true
    const variant = variants[index]
    const params = new URLSearchParams({ url: variant.ref || variant.url, index: item.index })
    if (item.postId) params.set('post', item.postId)
    save.href = '/download?' + params
    original.href = variant.url
    notify(feedback, '')
    preview = previewElement(video, variant, status, loading => {
      pending = loading
      update(index)
    }, resume, active.signal)
    if (!video) preview.alt = title
    status.before(preview)
    update(index)
  }

  copy.onclick = async () => {
    const { signal } = active
    try {
      await navigator.clipboard.writeText(variants[current].url)
      if (!signal.aborted) notify(feedback, 'Link copied.')
    } catch {
      if (!signal.aborted) notify(feedback, 'Copy unavailable. Use the menu on Open original to copy the link.', true)
    }
  }
  save.onclick = event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    const { signal } = active
    downloadTarget(save, feedback, () => !signal.aborted)
  }
  signal.addEventListener('abort', () => active.abort(), { once: true })
  choose(0)
  loadHeaders(0)
  queueMicrotask(() => {
    if (!signal.aborted) {
      for (let i = 1; i < variants.length; i++) loadHeaders(i)
    }
  })
  $('#cards').append(card)
  return () => ({ url: variants[current].ref || variants[current].url, post: item.postId, index: item.index })
}

bundle.onsubmit = () => {
  const { signal } = session
  bundle.elements.items.value = JSON.stringify(selections.map(selected => selected()))
  downloadTarget(bundle, $('#bundle-status'), () => !signal.aborted)
}

function reset() {
  session?.abort()
  session = null
  selections = []
  $('#cards').replaceChildren()
  results.hidden = true
  bundle.hidden = true
  bundle.elements.items.value = ''
  notify(message, '')
  notify($('#bundle-status'), '')
  setBusy(false)
}

function setBusy(busy) {
  $('.go').disabled = busy
  $('.go span').textContent = busy ? 'Looking…' : ($('#lookup').hasAttribute('data-samples') ? 'Load samples' : 'Get media')
  $('#lookup').setAttribute('aria-busy', String(busy))
}

function edited() {
  inputVersion++
  $('#clear').hidden = !input.value && results.hidden
  // A pending lookup must never populate the cards after the input changes.
  if ($('.go').disabled) reset()
}

input.oninput = edited
$('#clear').onclick = () => {
  reset()
  input.value = ''
  edited()
  input.focus()
}
$('#paste').onclick = async () => {
  const before = inputVersion
  try {
    const text = await navigator.clipboard.readText()
    if (before !== inputVersion) return
    input.value = text.trim()
    edited()
    notify(message, '')
  } catch {
    if (before !== inputVersion) return
    notify(message, 'Paste directly into the field using your keyboard or touch menu.', true)
  }
  input.focus()
}

$('#lookup').onsubmit = async event => {
  event.preventDefault()
  inputVersion++
  reset()
  if ($('#lookup').hasAttribute('data-samples') && input.value.trim() !== 'samples') {
    notify(message, 'Live links are disabled. Enter “samples” to test generated media.', true)
    return
  }
  session = new AbortController()
  const { signal } = session
  setBusy(true)
  $('#clear').hidden = false
  notify(message, 'Looking for media…')
  try {
    const list = $('#lookup').hasAttribute('data-friends')
      ? await readJSON('/resolve', signal, 35000, {
          method: 'POST', body: new URLSearchParams({ url: input.value.trim() })
        })
      : await readJSON('/resolve?details=1&url=' + encodeURIComponent(input.value.trim()), signal, 35000)
    if (signal.aborted) return
    if (!list.length) throw new Error('No supported media found. Try another public post.')
    const getMetadata = metadataQueue(signal)
    selections = list.map(item => renderCard(item, list.length, getMetadata, signal))
    notify(message, '')
    const count = $('#count')
    count.textContent = list.length === 1 ? '1 media item' : list.length + ' media items'
    bundle.hidden = list.length < 2
    results.classList.toggle('single', list.length === 1)
    results.hidden = false
    count.focus({ preventScroll: true })
    results.scrollIntoView({ block: 'start' })
  } catch (error) {
    if (!signal.aborted) notify(message, error.message, true)
  } finally {
    if (!signal.aborted) setBusy(false)
  }
}

// Keep native GET submission disabled until the lookup handler is installed.
setBusy(false)

if ($('#beta')) {
  const box = $('#feedback')
  const note = $('#note')
  $('#report').onclick = () => box.showModal()
  $('#dismiss').onclick = () => box.close()
  box.onclose = () => {
    note.value = ''
    $('#copied').textContent = ''
  }
  $('#copy-report').onclick = async () => {
    const text = note.value.trim()
    if (!text || /https?:\/\/|www\./i.test(text)) {
      notify($('#copied'), 'Describe the issue without links.', true)
      return
    }
    try {
      await navigator.clipboard.writeText('MediaRip • ' + $('#topic').value + '\n' + text)
      notify($('#copied'), 'Copied. Send it in your invitation chat.')
    } catch {
      note.select()
      notify($('#copied'), 'Copy the selected text manually.', true)
    }
  }
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload() })
}
