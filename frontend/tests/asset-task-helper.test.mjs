import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

function moduleUrl(path) {
  const js = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText
  return 'data:text/javascript;base64,' + Buffer.from(js).toString('base64')
}

const helper = await import(moduleUrl('../src/v2/features/assets/assetTaskHelper.ts'))

const sampleMenu = [
  {
    id: 1,
    code: 'i2i',
    name: '单图生图',
    media_type: 'image',
    has_image_workflow: true,
    has_single_image_workflow: true,
    has_video_workflow: false,
    tela_supports_image: false,
    tela_supports_video: false,
  },
  {
    id: 2,
    code: 'ref_image',
    name: '参考图生图',
    media_type: 'image',
    has_image_workflow: false,
    has_video_workflow: false,
    tela_supports_image: true,
    tela_supports_video: false,
  },
  {
    id: 3,
    code: 'i2v',
    name: '图生视频',
    media_type: 'video',
    has_image_workflow: true,
    has_video_workflow: false,
    tela_supports_image: true,
    tela_supports_video: false,
  },
  {
    id: 4,
    code: 'multiref',
    name: '多参考视频',
    media_type: 'video',
    has_image_workflow: false,
    has_video_workflow: false,
    tela_supports_image: true,
    tela_supports_video: true,
  },
  {
    id: 5,
    code: 'video_inpaint',
    name: '视频局部重绘',
    media_type: 'video',
    has_image_workflow: false,
    has_video_workflow: false,
    tela_supports_image: false,
    tela_supports_video: true,
  },
  {
    id: 6,
    code: 'motion_transfer',
    name: '动作迁移',
    media_type: 'video',
    has_image_workflow: true,
    has_video_workflow: true,
    tela_supports_image: false,
    tela_supports_video: false,
  },
  {
    id: 7,
    code: 'person_replace',
    name: '人物替换',
    media_type: 'video',
    has_image_workflow: false,
    has_video_workflow: true,
    tela_supports_image: false,
    tela_supports_video: true,
  },
]

test('filterGenerationTypesForAction filters video workflows by video input parameter and Tela modes', () => {
  const videoWithTela = helper.filterGenerationTypesForAction(sampleMenu, 'video_task', true).map(x => x.code)
  assert.deepEqual(videoWithTela, ['multiref', 'video_inpaint', 'motion_transfer', 'person_replace'])

  const videoWithoutTela = helper.filterGenerationTypesForAction(sampleMenu, 'video_task', false).map(x => x.code)
  assert.deepEqual(videoWithoutTela, ['motion_transfer', 'person_replace'])

  const comfyVideoOnly = helper.filterGenerationTypesForAction(sampleMenu, 'gen_from_video', true).map(x => x.code)
  assert.deepEqual(comfyVideoOnly, ['motion_transfer', 'person_replace'])

  const telaImg = helper.filterGenerationTypesForAction(sampleMenu, 'tela_image', true).map(x => x.code)
  assert.deepEqual(telaImg, ['ref_image', 'i2v', 'multiref'])

  const singleImgVideo = helper.filterGenerationTypesForAction(sampleMenu, 'single_image_video_task', true).map(x => x.code)
  assert.ok(!singleImgVideo.includes('video_inpaint'))
  assert.ok(singleImgVideo.includes('i2v'))
  assert.ok(singleImgVideo.includes('multiref'))
})

test('compatibleComfyWorkflows and findPrimaryMediaParameter pick workflows containing video input', () => {
  const workflows = [
    {
      workflow_version_id: 10,
      name: 'ImageOnly',
      parameters: [{ key: 'input_image', type: 'image' }, { key: 'prompt', type: 'textarea' }],
    },
    {
      workflow_version_id: 20,
      name: 'VideoTransfer',
      parameters: [
        { key: 'target_image', type: 'image', media_order: 2 },
        { key: 'source_video', type: 'video', media_order: 1 },
      ],
    },
  ]

  const matched = helper.compatibleComfyWorkflows(workflows, 'video')
  assert.deepEqual(matched.map(w => w.workflow_version_id), [20])

  const primaryVideo = helper.findPrimaryMediaParameter(matched[0], 'video')
  assert.equal(primaryVideo?.key, 'source_video')
})

test('buildTelaTaskParamsList creates valid payloads for image and video Tela modes', () => {
  const defaultVideo = helper.defaultTelaOptions('i2v')
  assert.equal(defaultVideo.aspect, '9:16')
  assert.equal(defaultVideo.megapixels, '0.98')
  assert.equal(defaultVideo.seconds, 15)

  const defaultImage = helper.defaultTelaOptions('ref_image')
  assert.equal(defaultImage.aspect, '16:9')
  assert.equal(defaultImage.megapixels, '4mp')

  // 1) Batch i2v with 2 candidates
  const i2vOpts = { ...defaultVideo, station: 3, prompt: 'slow zoom', seed: 100, candidates: 2 }
  const i2v = helper.buildTelaTaskParamsList('i2v', [11, 12], 'image', i2vOpts)
  assert.equal(i2v.error, '')
  assert.equal(i2v.rows.length, 4)
  assert.deepEqual(i2v.rows.map(r => [r.media_ids, r.seed]), [
    [[11], 100],
    [[11], 101],
    [[12], 100],
    [[12], 101],
  ])

  // 2) start_end consecutive pairing for 3 images
  const seOpts = {
    ...helper.defaultTelaOptions('start_end'),
    station: 3,
    prompt: 'smooth morph',
    combineMode: 'pair_consecutive',
    reverse: false,
  }
  const se = helper.buildTelaTaskParamsList('start_end', [1, 2, 3], 'image', seOpts)
  assert.equal(se.error, '')
  assert.deepEqual(se.rows.map(r => r.media_ids), [
    [1, 2],
    [2, 3],
  ])

  // 3) multiref combining 2 videos + extra image + audio ordered image -> video -> audio
  const mrOpts = {
    ...helper.defaultTelaOptions('multiref'),
    station: 3,
    prompt: 'combine shots',
    combineMode: 'combined',
    extraImageIds: [88],
    audioResourceId: 99,
  }
  const mr = helper.buildTelaTaskParamsList('multiref', [201, 202], 'video', mrOpts)
  assert.equal(mr.error, '')
  assert.equal(mr.rows.length, 1)
  assert.deepEqual(mr.rows[0].media_ids, [88, 201, 202, 99])

  // 4) person_replace on multiple videos with role image + extra ref image
  const prOpts = {
    ...helper.defaultTelaOptions('person_replace'),
    station: 3,
    prompt: 'replace protagonist',
    partnerImageId: 50,
    extraImageIds: [51, 52],
    swap_engine: 'viggle_swap',
    duration_mode: 'full',
  }
  const pr = helper.buildTelaTaskParamsList('person_replace', [301, 302], 'video', prOpts)
  assert.equal(pr.error, '')
  assert.deepEqual(pr.rows.map(r => r.media_ids), [
    [301, 50, 51, 52],
    [302, 50, 51, 52],
  ])
  assert.equal(pr.rows[0].swap_engine, 'viggle_swap')
  assert.equal(pr.rows[0].duration_mode, 'full')
  assert.equal('seconds' in pr.rows[0], false)

  // 5) video_inpaint requires mask
  const viMissingMask = helper.buildTelaTaskParamsList(
    'video_inpaint',
    [301],
    'video',
    { ...helper.defaultTelaOptions('video_inpaint'), station: 3, prompt: 'remove object' },
  )
  assert.ok(viMissingMask.error.length > 0)
})
