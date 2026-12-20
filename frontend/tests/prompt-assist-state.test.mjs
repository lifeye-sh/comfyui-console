import assert from 'node:assert/strict'
import test from 'node:test'

import {
  buildPromptAssistPayload,
  computePopoverPosition,
  inferPromptAssistMode,
  isVideoPromptMode,
  supportsH3Windowing,
  VIDEO_STYLE_OPTIONS,
} from '../src/v2/components/promptAssistState.ts'

test('VIDEO_STYLE_OPTIONS includes H3 default, Seedance, WAN, and general', () => {
  const keys = VIDEO_STYLE_OPTIONS.map((o) => o.value)
  assert.deepEqual(keys, ['h3', 'seedance', 'wan', 'general'])
})

test('inferPromptAssistMode resolves provider, generation type code, and mediaType', () => {
  assert.equal(inferPromptAssistMode({ executionProvider: 'gemini_image' }), 'gemini_image')
  assert.equal(inferPromptAssistMode({ executionProvider: 'tela', mode: 'start_end' }), 'start_end')
  assert.equal(inferPromptAssistMode({ executionProvider: 'comfyui', generationTypeCode: 'i2v', mediaType: 'video' }), 'i2v')
  assert.equal(inferPromptAssistMode({ executionProvider: 'comfyui', generationTypeCode: 'custom_vid', mediaType: 'video' }), 'video_workflow')
  assert.equal(inferPromptAssistMode({ executionProvider: 'comfyui', generationTypeCode: 'custom_img', mediaType: 'image' }), 'image_workflow')
})

test('isVideoPromptMode and supportsH3Windowing respect video style', () => {
  assert.equal(isVideoPromptMode('i2v'), true)
  assert.equal(isVideoPromptMode('video_workflow'), true)
  assert.equal(isVideoPromptMode('t2i'), false)

  assert.equal(supportsH3Windowing('i2v', 'h3', 0), true)
  assert.equal(supportsH3Windowing('i2v', 'seedance', 0), false)
  assert.equal(supportsH3Windowing('i2v', 'wan', 0), false)
  assert.equal(supportsH3Windowing('multiref', 'h3', 2), false)
})

test('buildPromptAssistPayload returns undefined when disabled and defaults video_style to h3', () => {
  const off = buildPromptAssistPayload(
    { autoEnabled: false, providerId: 3, language: '中文', videoStyle: 'seedance', useImages: true },
    { mode: 'i2v' },
  )
  assert.equal(off, undefined)

  const on = buildPromptAssistPayload(
    { autoEnabled: true, providerId: 5, language: 'English', videoStyle: 'wan', useImages: true },
    { mode: 'i2v', seconds: 8, promptKey: 'prompt' },
  )
  assert.deepEqual(on, {
    enabled: true,
    provider_id: 5,
    language: 'English',
    video_style: 'wan',
    use_images: true,
    mode: 'i2v',
    seconds: 8,
    prompt_key: 'prompt',
  })
})

test('computePopoverPosition uses bottom sheet on mobile and clamps desktop popovers inside viewport', () => {
  const mobile = computePopoverPosition(
    { left: 120, right: 154, top: 200, bottom: 232 },
    { width: 296, height: 240 },
    { width: 390, height: 844 },
  )
  assert.deepEqual(mobile, { mobile: true, left: 0, top: 0, placement: 'sheet' })

  // Desktop left-side button: must clamp left to pad (8px) instead of overflowing negative x
  const desktopLeft = computePopoverPosition(
    { left: 110, right: 138, top: 180, bottom: 206 },
    { width: 296, height: 240 },
    { width: 1280, height: 800 },
  )
  assert.equal(desktopLeft.mobile, false)
  assert.equal(desktopLeft.left, 8)
  assert.equal(desktopLeft.top, 212)
  assert.equal(desktopLeft.placement, 'bottom')

  // Desktop bottom-right button: must flip upward when insufficient space below
  const desktopBottom = computePopoverPosition(
    { left: 1200, right: 1228, top: 680, bottom: 706 },
    { width: 296, height: 240 },
    { width: 1280, height: 800 },
  )
  assert.equal(desktopBottom.mobile, false)
  assert.equal(desktopBottom.left, 932)
  assert.equal(desktopBottom.top, 434)
  assert.equal(desktopBottom.placement, 'top')
})
