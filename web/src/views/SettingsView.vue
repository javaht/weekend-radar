<template>
  <div class="mx-auto max-w-[880px] space-y-5 px-4 pb-20 pt-5 sm:px-6">
    <!-- Webhook 实时测试调试台 -->
    <section class="panel p-5">
      <div>
        <h2 class="text-[16px] font-semibold tracking-tight text-ink">Webhook 推送通道调试台</h2>
        <p class="mt-1 text-[12px] text-muted">「触发单次测试」只发一条测试消息、不写配置；「保存渠道配置」写入 config.local.ini（不进 git），支持设默认渠道</p>
      </div>

      <div class="mt-4 grid grid-cols-1 gap-4 md:grid-cols-3">
        <div>
          <label class="field-label">推送渠道 (Channel)</label>
          <select v-model="testChannel" class="field">
            <option v-for="ch in supportedChannels" :key="ch" :value="ch">
              {{ channelPresets[ch]?.name || ch }} ({{ ch }})
            </option>
          </select>
          <p class="mt-1.5 truncate text-[11px] text-muted-soft">{{ currentChannelMeta.desc }}</p>
        </div>

        <div>
          <label class="field-label">{{ currentChannelMeta.urlLabel }}</label>
          <div class="relative">
            <input
              v-model="testWebhook"
              :type="showChannelCreds ? 'text' : 'password'"
              autocomplete="off"
              :placeholder="currentChannelMeta.urlPlaceholder"
              class="field pr-14"
            />
            <button
              type="button"
              @click="showChannelCreds = !showChannelCreds"
              class="absolute right-2 top-1/2 -translate-y-1/2 rounded px-1.5 py-0.5 text-[10px] text-muted hover:bg-surface-soft hover:text-ink"
            >
              {{ showChannelCreds ? '隐藏' : '显示' }}
            </button>
          </div>
          <p class="mt-1.5 truncate text-[11px] text-muted-soft">{{ currentChannelMeta.urlHint }}</p>
        </div>

        <div>
          <label class="field-label">{{ currentChannelMeta.secretLabel }}</label>
          <input
            v-model="testSecret"
            :type="showChannelCreds ? 'text' : 'password'"
            autocomplete="off"
            :placeholder="currentChannelMeta.secretPlaceholder"
            class="field"
          />
          <p class="mt-1.5 truncate text-[11px] text-muted-soft">{{ currentChannelMeta.secretHint }}</p>
        </div>
      </div>

      <div class="mt-4 flex flex-wrap items-center justify-between gap-4 border-t border-hairline pt-4">
        <div class="min-w-0 text-[12px]">
          <span v-if="loadingChannel" class="text-muted-soft">正在读取已保存配置…</span>
          <span
            v-else-if="testResult"
            :class="testResult.ok ? 'text-accent-green' : 'font-medium text-accent'"
          >
            {{ testResult.ok ? '测试推送发送成功' : `推送失败: ${testResult.err || testResult.body}` }}
          </span>
          <span v-else class="text-muted-soft">尚未测试</span>
          <div v-if="defaultChannelHint" class="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-muted-soft">
            <span>{{ defaultChannelHint }}</span>
            <button
              type="button"
              @click="setAsDefaultChannel(testChannel)"
              class="font-medium text-accent-blue hover:underline"
            >
              设为默认渠道
            </button>
          </div>
        </div>

        <div class="flex flex-shrink-0 items-center gap-2">
          <button
            @click="handleSaveChannel"
            :disabled="loadingChannel || savingChannel"
            class="tactile-button flex h-[38px] items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-3.5 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:opacity-50"
          >
            <span v-if="savingChannel" class="h-3 w-3 animate-spin rounded-full border-2 border-muted border-t-transparent"></span>
            <span>{{ savingChannel ? '保存中…' : (savedChannelOk ? '已保存' : '保存渠道配置') }}</span>
          </button>
          <button @click="handleTestPush" :disabled="testing" class="btn-primary">
            <span v-if="testing" class="h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent"></span>
            <span>触发单次测试</span>
          </button>
        </div>
      </div>
    </section>

    <!-- 在线配置编辑器 -->
    <section class="panel p-5">
      <div class="flex flex-wrap items-center justify-between gap-3 border-b border-hairline pb-4">
        <div>
          <h2 class="text-[16px] font-semibold tracking-tight text-ink">集中化参数配置 (config.ini)</h2>
          <p class="mt-1 text-[12px] text-muted">下拉/开关立即保存，文本框失焦后自动保存，热载入生效</p>
        </div>
        <button
          v-if="loadError"
          @click="loadConfigData"
          class="tactile-button rounded-xl border border-accent/30 bg-accent-soft px-3 py-1.5 text-[11px] font-medium text-accent"
        >
          重试加载
        </button>
      </div>

      <!-- CATEGORY_PUSH_PREFS_SECTION -->
      <div class="pt-4">
        <GenrePrefs />
      </div>

      <div v-if="loadingConfig" class="py-12 text-center text-[12px] text-muted-soft">
        正在读取配置...
      </div>

      <div v-else-if="loadError" class="py-10 text-center text-[12px] text-accent">
        配置加载失败：{{ loadError }}
      </div>

      <div v-else class="space-y-6 pt-4">
        <!-- 1. [radar] 核心规则 -->
        <div>
          <h3 class="mb-3 font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
            [radar] 引擎规则
          </h3>
          <div class="grid grid-cols-1 gap-4 sm:grid-cols-4">
            <div>
              <label class="field-label">默认城市 (city)</label>
              <select
                v-model="configSections.radar.city"
                @change="onDefaultCityChange"
                class="field"
              >
                <option v-for="c in cityPresets" :key="c" :value="c">{{ c }}</option>
              </select>
            </div>
            <div>
              <label class="field-label">时间窗口天数 (window_days)</label>
              <input
                v-model="configSections.radar.window_days"
                @blur="savePatch({ radar: { window_days: String(configSections.radar.window_days || 15) } })"
                type="number"
                placeholder="例: 30"
                class="field"
              />
            </div>
            <div>
              <label class="field-label">仅保留周末 (weekend_only)</label>
              <select
                v-model="configSections.radar.weekend_only"
                @change="savePatch({ radar: { weekend_only: configSections.radar.weekend_only } })"
                class="field"
              >
                <option value="true">true (仅看周末及多日跨周末)</option>
                <option value="false">false (包含工作日活动)</option>
              </select>
            </div>
            <div>
              <label class="field-label">多城并发数 (city_concurrency)</label>
              <select
                v-model="configSections.radar.city_concurrency"
                @change="savePatch({ radar: { city_concurrency: configSections.radar.city_concurrency } })"
                class="field"
              >
                <option value="1">1（严格串行）</option>
                <option value="2">2（稳妥低并发）</option>
                <option value="3">3（推荐）</option>
                <option value="4">4（较快）</option>
                <option value="6">6（高并发）</option>
              </select>
            </div>
          </div>
        </div>

        <!-- 2. [llm] 客户端配置 -->
        <div class="border-t border-hairline pt-4">
          <h3 class="mb-3 font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
            [llm] 大语言模型网关
          </h3>
          <div class="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label class="field-label">Provider 预设</label>
              <select v-model="configSections.llm.provider" @change="onProviderChange" class="field">
                <option v-for="p in providers" :key="p.name" :value="p.name">{{ p.name }}</option>
              </select>
            </div>
            <div>
              <label class="field-label">接口地址 (base_url)</label>
              <input
                v-model="configSections.llm.base_url"
                @blur="savePatch({ llm: { base_url: configSections.llm.base_url } })"
                type="text"
                placeholder="留空自动取 Provider 默认地址"
                class="field"
              />
            </div>
            <div>
              <label class="field-label">模型名称 (model)</label>
              <div class="flex gap-2">
                <select
                  v-if="modelOptions.length && !modelManual"
                  v-model="configSections.llm.model"
                  @change="savePatch({ llm: { model: configSections.llm.model } })"
                  class="field min-w-0"
                >
                  <option v-for="m in modelOptions" :key="m" :value="m">{{ m }}</option>
                </select>
                <input
                  v-else
                  v-model="configSections.llm.model"
                  @blur="savePatch({ llm: { model: configSections.llm.model } })"
                  type="text"
                  class="field min-w-0"
                  placeholder="例: deepseek-chat"
                />
                <button
                  type="button"
                  @click="handleFetchModels"
                  :disabled="fetchingModels"
                  title="从网关 /models 接口自动拉取可用模型"
                  class="tactile-button flex h-[34px] flex-shrink-0 items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-2.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink disabled:opacity-50"
                >
                  <span v-if="fetchingModels" class="h-3 w-3 animate-spin rounded-full border-2 border-muted border-t-transparent"></span>
                  <svg v-else class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 12a9 9 0 0 0-9-9 9 9 0 0 0-6.7 3M3 12a9 9 0 0 0 9 9 9 9 0 0 0 6.7-3" />
                    <path d="M3 4v5h5M21 20v-5h-5" />
                  </svg>
                  <span>获取模型</span>
                </button>
              </div>
            </div>
          </div>
          <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <span v-if="modelNote" class="text-[11px]" :class="modelFetchOk ? 'text-accent-green' : 'text-accent'">
              {{ modelNote }}
            </span>
            <button
              v-if="modelOptions.length"
              type="button"
              @click="modelManual = !modelManual"
              class="text-[11px] text-muted underline-offset-2 hover:text-ink hover:underline"
            >
              {{ modelManual ? '从列表选择' : '手动输入模型 id' }}
            </button>
          </div>
          <div class="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-4">
            <div class="sm:col-span-2">
              <label class="field-label">API 密钥 (key)</label>
              <div class="flex items-center gap-2">
                <div class="relative flex-1">
                  <input
                    v-model="configSections.llm.key"
                    @blur="onKeyBlur"
                    :type="showKey ? 'text' : 'password'"
                    autocomplete="off"
                    placeholder="输入新密钥后移开焦点自动保存；留空读取环境变量"
                    class="field pr-16"
                  />
                  <button
                    type="button"
                    @click="toggleShowKey"
                    :disabled="revealingKey"
                    class="absolute right-2 top-1/2 -translate-y-1/2 rounded-md px-2 py-1 text-[11px] text-muted hover:bg-surface-soft hover:text-ink disabled:opacity-50"
                  >{{ revealingKey ? '…' : (showKey ? '隐藏' : '显示') }}</button>
                </div>
                <button
                  v-if="keyConfigured"
                  type="button"
                  @click="clearLlmKey"
                  class="tactile-button h-[36px] flex-shrink-0 rounded-xl border border-hairline bg-white px-2.5 text-[11px] text-muted hover:border-accent/40 hover:text-accent"
                >
                  清除密钥
                </button>
              </div>
              <p class="mt-1 text-[11px] text-muted-soft">
                {{ keyConfigured ? '已设置密钥（安全掩码展示，空输入不会误覆盖）；点击「清除密钥」可删除。' : '尚未设置密钥（将尝试读取环境变量）。' }}仅写入 git 忽略的 config.local.ini。
              </p>
            </div>
            <div>
              <label class="field-label">协议 (mode)</label>
              <select
                v-model="configSections.llm.mode"
                @change="savePatch({ llm: { mode: configSections.llm.mode } })"
                class="field"
              >
                <option value="auto">auto（自动探测）</option>
                <option value="openai">openai</option>
                <option value="anthropic">anthropic</option>
              </select>
            </div>
            <div>
              <label class="field-label">LLM 并发上限 (concurrency)</label>
              <select
                v-model="configSections.llm.concurrency"
                @change="savePatch({ llm: { concurrency: configSections.llm.concurrency } })"
                class="field"
              >
                <option value="1">1（严格串行）</option>
                <option value="2">2（推荐防 429）</option>
                <option value="3">3</option>
                <option value="4">4</option>
              </select>
            </div>
          </div>
        </div>

        <!-- 2.5 [embedding] 向量与重排模型配置 -->
        <div class="border-t border-hairline pt-4">
          <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
              [embedding] 向量与重排模型（语义召回 + 结果精排）
            </h3>
            <div v-if="embOnline" class="flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-muted">
              <span class="rounded-full border border-hairline bg-surface-soft px-2 py-0.5">
                向量：{{ embConfig.provider_name }} · {{ embConfig.active_dimension }}d · {{ embConfig.index_docs }}条
              </span>
              <span class="rounded-full border border-hairline bg-surface-soft px-2 py-0.5">
                重排：{{ embConfig.reranker_name }}
              </span>
            </div>
            <span
              v-else
              class="rounded-full border border-accent-amber/30 bg-accent-amber/10 px-2 py-0.5 text-[10px] text-accent-amber"
            >
              Agent 服务未连接（端口 8001）
            </span>
          </div>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-12">
            <div class="sm:col-span-3">
              <label class="field-label">接口地址 (base_url)</label>
              <input
                v-model="embConfig.base_url"
                @blur="saveEmbeddingPatch({ base_url: embConfig.base_url })"
                type="text"
                placeholder="例: https://api.siliconflow.cn/v1"
                class="field"
              />
            </div>

            <div class="sm:col-span-4">
              <label class="field-label">
                <span>Embedding 向量</span>
                <span class="ml-1.5 rounded border border-accent-blue/30 bg-accent-blue/10 px-1.5 py-0.5 text-[10px] font-medium leading-none text-accent-blue">
                  语义召回
                </span>
              </label>
              <select
                v-if="embModelOptions.length && !embModelManual"
                v-model="embConfig.model"
                @change="saveEmbeddingPatch({ model: embConfig.model })"
                class="field min-w-0"
              >
                <option value="">留空（本地 256d 哈希向量）</option>
                <option v-for="m in embModelOptions" :key="m" :value="m">{{ m }}</option>
              </select>
              <input
                v-else
                v-model="embConfig.model"
                @blur="saveEmbeddingPatch({ model: embConfig.model })"
                type="text"
                class="field min-w-0"
                placeholder="例: BAAI/bge-m3（转向量库用）"
              />
            </div>

            <div class="sm:col-span-5">
              <label class="field-label">
                <span>Rerank 重排</span>
                <span class="ml-1.5 rounded border border-accent-amber/35 bg-accent-amber/10 px-1.5 py-0.5 text-[10px] font-medium leading-none text-accent-amber">
                  结果精排
                </span>
              </label>
              <div class="flex gap-2">
                <select
                  v-if="rerankModelOptions.length && !embModelManual"
                  v-model="embConfig.rerank_model"
                  @change="saveEmbeddingPatch({ rerank_model: embConfig.rerank_model })"
                  class="field min-w-0"
                >
                  <option value="">留空（本地多因子重排）</option>
                  <option v-for="m in rerankModelOptions" :key="m" :value="m">{{ m }}</option>
                </select>
                <input
                  v-else
                  v-model="embConfig.rerank_model"
                  @blur="saveEmbeddingPatch({ rerank_model: embConfig.rerank_model })"
                  type="text"
                  class="field min-w-0"
                  placeholder="例: BAAI/bge-reranker-v2-m3（精排打分用）"
                />
                <button
                  type="button"
                  @click="handleFetchEmbModels"
                  :disabled="fetchingEmbModels"
                  title="从网关 /models 接口同时拉取 Embedding 与 Rerank 模型列表"
                  class="tactile-button flex h-[34px] flex-shrink-0 items-center gap-1.5 rounded-xl border border-hairline bg-surface-soft px-2.5 text-[11px] font-medium text-muted transition-colors hover:border-ink/30 hover:text-ink disabled:opacity-50"
                >
                  <span v-if="fetchingEmbModels" class="h-3 w-3 animate-spin rounded-full border-2 border-muted border-t-transparent"></span>
                  <svg v-else class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 12a9 9 0 0 0-9-9 9 9 0 0 0-6.7 3M3 12a9 9 0 0 0 9 9 9 9 0 0 0 6.7-3" />
                    <path d="M3 4v5h5M21 20v-5h-5" />
                  </svg>
                  <span>获取模型</span>
                </button>
              </div>
            </div>
          </div>

          <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <span v-if="embModelNote" class="text-[11px]" :class="embModelFetchOk ? 'text-accent-green' : 'text-accent'">
              {{ embModelNote }}
            </span>
            <button
              v-if="embModelOptions.length || rerankModelOptions.length"
              type="button"
              @click="embModelManual = !embModelManual"
              class="text-[11px] text-muted underline-offset-2 hover:text-ink hover:underline"
            >
              {{ embModelManual ? '从列表选择' : '手动输入模型 id' }}
            </button>
          </div>

          <div class="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-4">
            <div class="sm:col-span-3">
              <label class="field-label">API 密钥 (key)</label>
              <div class="flex items-center gap-2">
                <div class="relative flex-1">
                  <input
                    v-model="embConfig.key"
                    @blur="onEmbKeyBlur"
                    :type="showEmbKey ? 'text' : 'password'"
                    autocomplete="off"
                    placeholder="输入向量/重排共用密钥后移开焦点自动保存；留空读取环境变量"
                    class="field pr-16"
                  />
                  <button
                    type="button"
                    @click="toggleShowEmbKey"
                    :disabled="revealingEmbKey"
                    class="absolute right-2 top-1/2 -translate-y-1/2 rounded-md px-2 py-1 text-[11px] text-muted hover:bg-surface-soft hover:text-ink disabled:opacity-50"
                  >{{ revealingEmbKey ? '…' : (showEmbKey ? '隐藏' : '显示') }}</button>
                </div>
                <button
                  v-if="embKeyConfigured"
                  type="button"
                  @click="clearEmbKey"
                  class="tactile-button h-[36px] flex-shrink-0 rounded-xl border border-hairline bg-white px-2.5 text-[11px] text-muted hover:border-accent/40 hover:text-accent"
                >
                  清除密钥
                </button>
              </div>
              <p class="mt-1 text-[11px] text-muted-soft">
                {{ embKeyConfigured ? '已设置密钥（安全掩码展示，空输入不会误覆盖）。' : '尚未设置独立密钥（将尝试读取环境变量）。' }}公用于 Embedding 向量召回与 Rerank 结果精排，仅写入 config.local.ini；留空模型名则自动回落本地算法。
              </p>
            </div>
            <div class="flex flex-col">
              <label class="field-label">向量索引操作</label>
              <button
                type="button"
                @click="handleResyncEmbeddingIndex"
                :disabled="syncingEmbIndex || !embOnline"
                class="tactile-button flex h-[36px] items-center justify-center gap-1.5 rounded-xl border border-hairline bg-white px-3 text-[12px] font-medium text-ink transition-colors hover:border-ink/30 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <span v-if="syncingEmbIndex" class="h-3 w-3 animate-spin rounded-full border-2 border-ink border-t-transparent"></span>
                <span>{{ syncingEmbIndex ? '同步重建中…' : '重建向量索引' }}</span>
              </button>
            </div>
          </div>
        </div>

        <!-- 3. [push] 推送策略 -->
        <div class="border-t border-hairline pt-4">
          <h3 class="mb-3 font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
            [push] 推送策略与防扰门槛
          </h3>
          <div class="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label class="field-label">启用推送 (enabled)</label>
              <select
                v-model="configSections.push.enabled"
                @change="savePatch({ push: { enabled: configSections.push.enabled } })"
                class="field"
              >
                <option value="true">true</option>
                <option value="false">false</option>
              </select>
            </div>
            <div>
              <label class="field-label">新增触发门槛 (min_new_changes)</label>
              <input
                v-model="configSections.push.min_new_changes"
                @blur="savePatch({ push: { min_new_changes: String(configSections.push.min_new_changes ?? 3) } })"
                type="number"
                placeholder="例: 3"
                class="field"
              />
            </div>
            <div>
              <label class="field-label">源失败推告警</label>
              <select
                v-model="configSections.push.notify_on_source_failure"
                @change="savePatch({ push: { notify_on_source_failure: configSections.push.notify_on_source_failure } })"
                class="field"
              >
                <option value="true">true（连续失败 ≥2 轮告警）</option>
                <option value="false">false</option>
              </select>
            </div>
          </div>

          <div class="mt-3">
            <label class="field-label">默认推送渠道（可多选，绿点表示已配置凭据）</label>
            <div class="mt-1 flex flex-wrap gap-2">
              <button
                v-for="ch in supportedChannels"
                :key="ch"
                type="button"
                @click="togglePushChannel(ch)"
                class="tactile-button inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-[12px] transition-colors"
                :class="activeChannels.includes(ch)
                  ? 'border-ink bg-ink font-medium text-white'
                  : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
              >
                <span
                  class="h-1.5 w-1.5 rounded-full"
                  :class="isChannelConfigured(ch) ? 'bg-accent-green' : 'bg-hairline'"
                ></span>
                <span>{{ channelPresets[ch]?.name || ch }}</span>
              </button>
            </div>
          </div>

          <div class="mt-4">
            <label class="field-label">推送城市白名单（可多选，留空表示全部城市允许推送）</label>
            <div class="mt-1 flex flex-wrap gap-1.5">
              <button
                type="button"
                @click="clearPushCitiesWhitelist"
                class="tactile-button rounded-full border px-2.5 py-1 text-[11px] transition-colors"
                :class="pushCitiesList.length === 0
                  ? 'border-ink bg-ink font-medium text-white'
                  : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
              >
                全部允许（不限制）
              </button>
              <button
                v-for="c in cityPresets"
                :key="'wl-' + c"
                type="button"
                @click="togglePushCityWhitelist(c)"
                class="tactile-button rounded-full border px-2.5 py-1 text-[11px] transition-colors"
                :class="pushCitiesList.includes(c)
                  ? 'border-ink bg-ink font-medium text-white'
                  : 'border-hairline bg-white text-muted hover:border-ink/30 hover:text-ink'"
              >
                {{ c }}
              </button>
            </div>
          </div>
        </div>

        <!-- 4. [sources] 数据源开关列表 -->
        <div class="border-t border-hairline pt-4">
          <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
              [sources] 数据源列表与健康状态 (共 {{ Object.keys(configSources).length }} 个)
            </h3>
            <button
              type="button"
              @click="$emit('navigate', 'console')"
              class="text-[11px] font-medium text-accent-blue hover:underline"
            >
              前往任务中控做 Probe 连通性探测 →
            </button>
          </div>
          <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div
              v-for="(val, key) in configSources"
              :key="key"
              class="flex items-center justify-between gap-3 rounded-xl border border-hairline bg-surface-soft px-3 py-2.5"
            >
              <div class="min-w-0 overflow-hidden">
                <div class="flex items-center gap-1.5">
                  <span
                    class="h-1.5 w-1.5 flex-shrink-0 rounded-full"
                    :class="sourceDotClass(key)"
                    :title="sourceHealthTitle(key)"
                  ></span>
                  <span class="truncate text-[12px] font-semibold text-ink">{{ sourceMeta(key).label }}</span>
                  <span class="rounded bg-white px-1 py-0.5 font-mono text-[9px] text-muted">{{ key }}</span>
                </div>
                <span class="mt-0.5 block truncate text-[10px] text-muted-soft">
                  {{ sourceHealthSubtitle(key, val) }}
                </span>
              </div>
              <button
                @click="toggleSource(key)"
                class="tactile-button flex-shrink-0 rounded-lg border px-2.5 py-1 font-mono text-[11px] transition-colors"
                :class="isSourceEnabled(val)
                  ? 'border-accent-green/30 bg-accent-green/10 text-accent-green'
                  : 'border-hairline bg-white text-muted-soft hover:text-muted'"
              >
                {{ isSourceEnabled(val) ? '已启用' : '已停用' }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <SaveFlash :state="saveFlash" :message="saveMsg" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { api, type SourceHealthItem } from '../api/client'
import {
  fetchEmbeddingModels,
  getEmbeddingConfig,
  revealEmbeddingKey,
  syncAgentRetrievalIndex,
  updateEmbeddingConfig,
} from '../api/agent'
import GenrePrefs from '../components/GenrePrefs.vue'
import SaveFlash from '../components/SaveFlash.vue'

defineProps<{
  city?: string
  taskStatus?: any
  dataVersion?: number
}>()

const emit = defineEmits<{
  (e: 'navigate', tab: string): void
  (e: 'city-changed', city: string): void
  (e: 'toast', msg: string, kind?: 'info' | 'ok' | 'error'): void
}>()

const supportedChannels = [
  'pushdeer', 'feishu', 'wecom', 'dingtalk', 'bark', 'telegram', 'serverchan'
]

const channelPresets: Record<string, {
  name: string
  desc: string
  urlLabel: string
  urlPlaceholder: string
  urlHint: string
  secretLabel: string
  secretPlaceholder: string
  secretHint: string
}> = {
  pushdeer: {
    name: 'PushDeer',
    desc: '轻量推送，支持 iOS / Mac / Android 客户端',
    urlLabel: '接口 Endpoint（可选自建）',
    urlPlaceholder: '例: https://api2.pushdeer.com/message/push',
    urlHint: '留空读配置；官方通道默认使用官方 Endpoint 即可',
    secretLabel: 'PushKey',
    secretPlaceholder: '例: PDU12345Txxxxxxxxxxxx',
    secretHint: 'PushDeer 客户端中生成的 PushKey',
  },
  feishu: {
    name: '飞书机器人',
    desc: '飞书群自定义机器人，支持交互式 Markdown 流式卡片',
    urlLabel: 'Webhook URL',
    urlPlaceholder: '例: https://open.feishu.cn/open-apis/bot/v2/hook/xxxx',
    urlHint: '留空读配置；群设置中添加自定义机器人获取',
    secretLabel: 'Secret / 加签密钥（可选）',
    secretPlaceholder: '例: xxxxxxxxxxxxxxxxxxxxxxxx',
    secretHint: '开启安全加签设置时填入；未开启请留空',
  },
  wecom: {
    name: '企业微信',
    desc: '企微群机器人，自动按 4096 字节安全截断',
    urlLabel: 'Webhook URL',
    urlPlaceholder: '例: https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx',
    urlHint: '留空读配置；填完整 Webhook 地址或只填右侧 key',
    secretLabel: '机器人 Key（与 URL 二选一）',
    secretPlaceholder: '例: 693a91f6-xxxx-xxxx-xxxx-xxxxxxxxxxxx',
    secretHint: '若未填 URL，填入 key 即可自动拼接官方地址',
  },
  dingtalk: {
    name: '钉钉机器人',
    desc: '钉钉群自定义机器人，支持签名校验与 Markdown 渲染',
    urlLabel: 'Webhook URL',
    urlPlaceholder: '例: https://oapi.dingtalk.com/robot/send?access_token=xxxx',
    urlHint: '留空读配置；群机器人设置中复制完整 Webhook',
    secretLabel: 'Secret / 加签密钥（可选）',
    secretPlaceholder: '例: SECxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx',
    secretHint: '开启「加签」安全选项时填入 SEC 开头的密钥',
  },
  bark: {
    name: 'Bark (iOS)',
    desc: 'iOS 极简推送工具，支持即时响铃与分组归档',
    urlLabel: '服务器 URL（可选）',
    urlPlaceholder: '例: https://api.day.app/',
    urlHint: '留空读配置；官方服务使用默认地址即可',
    secretLabel: 'Device Key',
    secretPlaceholder: '例: xxxxxxxxxxxxxxxxxxxxxxxx',
    secretHint: 'Bark App 首页显示的专属设备 Key',
  },
  telegram: {
    name: 'Telegram',
    desc: 'Telegram Bot 推送，HTML 富文本渲染',
    urlLabel: 'Bot Token（或完整 URL）',
    urlPlaceholder: '例: 123456789:ABCdefGhIJKlmNoPQRsTUVwxyz',
    urlHint: '留空读配置；从 @BotFather 创建获取',
    secretLabel: 'Chat ID',
    secretPlaceholder: '例: 123456789 或 @my_channel',
    secretHint: '接收消息的用户 ID、群组 ID 或公开频道名',
  },
  serverchan: {
    name: 'Server酱',
    desc: 'Server酱 Turbo 微信推送通道',
    urlLabel: '自定义 Webhook URL（可选）',
    urlPlaceholder: '例: https://sctapi.ftqq.com/xxxx.send',
    urlHint: '留空读配置；官方通道无需填写 URL',
    secretLabel: 'SendKey',
    secretPlaceholder: '例: SCTxxxxxxxxxxxxxxxxxxxxxxxxx',
    secretHint: 'Server酱后台分配的 SendKey',
  },
}

const SOURCE_META: Record<string, { label: string; tip: string }> = {
  bili: { label: 'B站会员购 (JSON)', tip: '稳定源，含封面/区间/票价' },
  cpp: { label: 'CPP 同人展 (JSON)', tip: '稳定源，漫展与同人活动' },
  bendibao: { label: '本地宝休闲 (HTML)', tip: '同城周末市集与展览' },
  douban: { label: '豆瓣同城 (HTML)', tip: '同城演出/展览/讲座' },
  manzhan: { label: '漫展网 (HTML)', tip: '漫展排期' },
  expo090: { label: '090漫展 (HTML)', tip: '易频控限流，按需开启' },
  huodongxing: { label: '活动行 (HTML)', tip: '易 IP 限流，本机可用' },
  damai: { label: '大麦网 (JSON)', tip: '强反爬拦截，通常停用' },
  xiudong: { label: '秀动 (HTML)', tip: '易命中验证页，通常停用' },
  chnmuseum: { label: '国家博物馆 (HTML)', tip: '北京专属场馆' },
  chncpa: { label: '国家大剧院 (HTML)', tip: '北京专属场馆' },
  artron: { label: '雅昌艺术展 (HTML)', tip: '美术馆与画展' },
  lianpu: { label: '联谱同城 (HTML)', tip: '科技与创客活动' },
  huodong: { label: '活动网 (HTML)', tip: '综合同城活动' },
  segmentfault: { label: '思否活动 (HTML)', tip: '开发者沙龙' },
  indienova: { label: 'Indienova (HTML)', tip: '独立游戏沙龙' },
  csdn: { label: 'CSDN 会议 (JSON)', tip: '稳定源，技术大会' },
  csdnfeed: { label: 'CSDN 资讯流 (HTML)', tip: '开发者活动文章' },
  csdncalendar: { label: 'CSDN 活动日历 (JSON)', tip: '稳定源，首页日历' },
  openatom: { label: '开放原子 (HTML)', tip: '开源社区活动' },
  oschina: { label: '开源中国 (JSON)', tip: '稳定源，技术沙龙' },
  zhandaren: { label: '展大人 (HTML)', tip: 'B2B 行业展会' },
  cncc: { label: '国家会议中心 (JSON)', tip: '北京专属 B2B 展会' },
  datexpo: { label: '好展会 (HTML)', tip: '易超时/空页，按需开启' },
  onezh: { label: '一展网 (HTML)', tip: '易超时/空页，按需开启' },
}

function sourceMeta(key: string) {
  return SOURCE_META[key] || { label: key, tip: '' }
}

const testChannel = ref('pushdeer')
const showChannelCreds = ref(false)
const currentChannelMeta = computed(() => {
  return channelPresets[testChannel.value] || {
    name: testChannel.value,
    desc: '自定义消息推送通道',
    urlLabel: 'Webhook URL / Endpoint',
    urlPlaceholder: '例: https://example.com/webhook',
    urlHint: '留空则读取 config.ini',
    secretLabel: 'Secret / Key（可选）',
    secretPlaceholder: '例: xxxxxxxxxxxxxxxx',
    secretHint: '留空则读取 config.ini',
  }
})

const testWebhook = ref('')
const testSecret = ref('')
const testing = ref(false)
const testResult = ref<any>(null)
const loadingChannel = ref(false)
const savingChannel = ref(false)
const savedChannelOk = ref(false)
let savedTimer: number | null = null

const channelConfigKeys: Record<string, { url: string; secret: string }> = {
  pushdeer: { url: 'endpoint', secret: 'pushkey' },
  feishu: { url: 'feishu_webhook', secret: 'feishu_secret' },
  wecom: { url: 'wecom_webhook', secret: 'wecom_key' },
  dingtalk: { url: 'dingtalk_webhook', secret: 'dingtalk_secret' },
  bark: { url: 'bark_url', secret: 'bark_key' },
  telegram: { url: 'telegram_bot_token', secret: 'telegram_chat_id' },
  serverchan: { url: 'webhook', secret: 'serverchan_sendkey' },
}

const currentChannelKeys = computed(() => channelConfigKeys[testChannel.value] || null)

const activeChannels = computed(() =>
  String(configSections.value?.push?.channel || '')
    .split(',')
    .map((s: string) => s.trim().toLowerCase())
    .filter(Boolean)
)

const pushCitiesList = computed(() =>
  String(configSections.value?.push?.push_cities || '')
    .split(/[,，、;；]/)
    .map((s: string) => s.trim())
    .filter(Boolean)
)

const defaultChannelHint = computed(() => {
  const list = activeChannels.value
  if (!list.length || list.includes(testChannel.value)) return ''
  return `正式推送默认渠道为 ${list.join('、')}`
})

function isChannelConfigured(ch: string): boolean {
  const push = configSections.value?.push || {}
  const keys = channelConfigKeys[ch]
  if (!keys) return false
  if (ch === 'pushdeer') return push.pushkey === '***' || Boolean(push.pushkey)
  if (ch === 'telegram') return Boolean(push.telegram_bot_token) && Boolean(push.telegram_chat_id)
  return Boolean(push[keys.url]) || Boolean(push[keys.secret])
}

const loadingConfig = ref(false)
const loadError = ref('')
const showKey = ref(false)
const revealingKey = ref(false)
const keyConfigured = ref(false)
const revealedKeyValue = ref('')
const providers = ref<any[]>([])
const cityPresets = ref<string[]>(['北京', '上海', '广州', '深圳', '杭州', '成都'])
const configSections = ref<any>({
  radar: {},
  llm: {},
  push: {},
  fetch: {},
})
const configSources = ref<Record<string, string>>({})
const healthMap = ref<Record<string, SourceHealthItem>>({})

const modelOptions = ref<string[]>([])
const modelManual = ref(false)
const fetchingModels = ref(false)
const modelNote = ref('')
const modelFetchOk = ref(false)

// [embedding] 向量与重排模型配置状态
const embOnline = ref(false)
const embConfig = ref({
  base_url: '',
  model: '',
  rerank_model: '',
  key: '',
  provider_name: 'local-hash',
  reranker_name: 'heuristic-multifactor',
  active_dimension: 256,
  index_docs: 0,
})
const showEmbKey = ref(false)
const revealingEmbKey = ref(false)
const embKeyConfigured = ref(false)
const revealedEmbKeyValue = ref('')
const embModelOptions = ref<string[]>([])
const rerankModelOptions = ref<string[]>([])
const embModelManual = ref(false)
const fetchingEmbModels = ref(false)
const embModelNote = ref('')
const embModelFetchOk = ref(false)
const syncingEmbIndex = ref(false)

const saveFlash = ref<'' | 'ok' | 'error'>('')
const saveMsg = ref('')
let flashTimer: number | null = null

function flash(kind: 'ok' | 'error', msg = '') {
  saveFlash.value = kind
  saveMsg.value = msg
  if (flashTimer) clearTimeout(flashTimer)
  flashTimer = window.setTimeout(() => { saveFlash.value = '' }, kind === 'ok' ? 800 : 4000)
}

function sourceDotClass(key: string) {
  const h = healthMap.value[key]
  if (!h) return 'bg-hairline'
  if (!h.last_ok) return 'bg-accent'
  if (h.warn_zero) return 'bg-accent-amber'
  return 'bg-accent-green'
}

function sourceHealthTitle(key: string) {
  const h = healthMap.value[key]
  if (!h) return '暂无近期运行记录'
  if (!h.last_ok) return `最近失败: ${h.last_err}`
  if (h.warn_zero) return `连续 ${h.zero_streak} 轮 0 产出`
  return `最近抓取 ${h.last_count} 条，成功率 ${Math.round(h.success_rate * 100)}%`
}

function sourceHealthSubtitle(key: string, val: string) {
  const meta = sourceMeta(key)
  const h = healthMap.value[key]
  const statText = h
    ? (h.last_ok ? `最近 ${h.last_count} 条 · 成功率 ${Math.round(h.success_rate * 100)}%` : `失败: ${h.last_err}`)
    : (meta.tip || val)
  return statText
}

async function applyServerConfigResponse(res: any, submittedKey?: string) {
  if (res?.sections) {
    configSections.value = res.sections
    keyConfigured.value = res.sections?.llm?.key === '***'
    if (submittedKey !== undefined) {
      revealedKeyValue.value = submittedKey
      if (showKey.value && submittedKey) {
        configSections.value.llm.key = submittedKey
      }
    } else if (showKey.value && revealedKeyValue.value) {
      configSections.value.llm.key = revealedKeyValue.value
    }
  }
  if (res?.sources) configSources.value = res.sources
}

async function savePatch(sectionsPatch: Record<string, any>, sourcesPatch?: Record<string, string>, clearSecrets?: string[], submittedKey?: string) {
  try {
    const res = await api.updateConfig(sectionsPatch, sourcesPatch, clearSecrets)
    await applyServerConfigResponse(res, submittedKey)
    flash('ok', '已保存')
    return true
  } catch (e: any) {
    flash('error', e.message || '保存失败')
    return false
  }
}

async function onDefaultCityChange() {
  const newCity = configSections.value.radar.city
  if (await savePatch({ radar: { city: newCity } })) {
    emit('city-changed', newCity)
  }
}

async function onProviderChange() {
  const prov = configSections.value.llm.provider
  const p = providers.value.find(x => x.name === prov)
  if (p) {
    configSections.value.llm.base_url = p.base_url
    configSections.value.llm.model = p.model
  }
  modelOptions.value = []
  modelManual.value = false
  modelNote.value = ''
  await savePatch({
    llm: {
      provider: prov,
      base_url: configSections.value.llm.base_url || '',
      model: configSections.value.llm.model || '',
    },
  })
}

async function onKeyBlur() {
  const val = String(configSections.value.llm.key ?? '')
  if (val === '***') return
  if (showKey.value && val === revealedKeyValue.value) return
  if (val.trim() === '') {
    if (keyConfigured.value) {
      configSections.value.llm.key = '***'
      showKey.value = false
      flash('error', '留空不会清空已有密钥；如需删除请点「清除密钥」')
    }
    return
  }
  await savePatch({ llm: { key: val.trim() } }, undefined, undefined, val.trim())
}

async function clearLlmKey() {
  if (!window.confirm('确认清除已保存的 LLM API 密钥？清除后将回落到环境变量。')) return
  const ok = await savePatch({ llm: { key: '' } }, undefined, ['llm.key'], '')
  if (ok) {
    keyConfigured.value = false
    revealedKeyValue.value = ''
    showKey.value = false
    configSections.value.llm.key = ''
  }
}

async function togglePushChannel(ch: string) {
  const cur = new Set(activeChannels.value)
  if (cur.has(ch)) {
    if (cur.size <= 1) {
      flash('error', '至少保留一个默认推送渠道')
      return
    }
    cur.delete(ch)
  } else {
    cur.add(ch)
  }
  const nextVal = supportedChannels.filter(x => cur.has(x)).join(',')
  configSections.value.push.channel = nextVal
  await savePatch({ push: { channel: nextVal } })
}

async function setAsDefaultChannel(ch: string) {
  const cur = new Set(activeChannels.value)
  cur.add(ch)
  const nextVal = supportedChannels.filter(x => cur.has(x)).join(',')
  configSections.value.push.channel = nextVal
  await savePatch({ push: { channel: nextVal } })
}

async function clearPushCitiesWhitelist() {
  configSections.value.push.push_cities = ''
  await savePatch({ push: { push_cities: '' } })
}

async function togglePushCityWhitelist(cityName: string) {
  const cur = new Set(pushCitiesList.value)
  if (cur.has(cityName)) {
    cur.delete(cityName)
  } else {
    cur.add(cityName)
  }
  const nextVal = cityPresets.value.filter(c => cur.has(c)).join(',')
  configSections.value.push.push_cities = nextVal
  await savePatch({ push: { push_cities: nextVal } })
}

async function handleFetchModels() {
  fetchingModels.value = true
  modelNote.value = ''
  try {
    const llm = configSections.value.llm || {}
    const res = await api.fetchModels({
      base_url: llm.base_url,
      key: llm.key,
      mode: llm.mode,
      provider: llm.provider,
    })
    modelFetchOk.value = res.ok
    if (res.ok) {
      modelOptions.value = res.models
      modelManual.value = false
      if (res.current && !res.models.includes(res.current)) {
        modelNote.value = `已获取 ${res.count} 个模型；当前「${res.current}」不在列表中，请重新选择`
      } else {
        modelNote.value = `已获取 ${res.count} 个模型 · ${res.note}`
      }
    } else {
      modelNote.value = res.note || '获取失败，请检查接口地址与密钥'
    }
  } catch (e: any) {
    modelFetchOk.value = false
    modelNote.value = `获取失败: ${e.message}`
  } finally {
    fetchingModels.value = false
  }
}

function applyEmbConfigResponse(res: any, submittedKey?: string) {
  if (!res) return
  embOnline.value = true
  embConfig.value = {
    base_url: res.base_url || '',
    model: res.model || '',
    rerank_model: res.rerank_model || '',
    key: res.key || '',
    provider_name: res.provider_name || 'local-hash',
    reranker_name: res.reranker_name || 'heuristic-multifactor',
    active_dimension: Number(res.active_dimension || 256),
    index_docs: Number(res.index_docs || 0),
  }
  embKeyConfigured.value = Boolean(res.key_configured || res.key === '***')
  if (submittedKey !== undefined) {
    revealedEmbKeyValue.value = submittedKey
    if (showEmbKey.value && submittedKey) {
      embConfig.value.key = submittedKey
    }
  } else if (showEmbKey.value && revealedEmbKeyValue.value) {
    embConfig.value.key = revealedEmbKeyValue.value
  }
}

async function loadEmbeddingData() {
  const res = await getEmbeddingConfig()
  if (res) {
    applyEmbConfigResponse(res)
  } else {
    embOnline.value = false
  }
}

async function saveEmbeddingPatch(
  patch: { base_url?: string; model?: string; rerank_model?: string; key?: string; clear_key?: boolean; resync?: boolean },
  submittedKey?: string
) {
  try {
    const res = await updateEmbeddingConfig(patch)
    applyEmbConfigResponse(res, submittedKey)
    flash('ok', '已保存')
    return true
  } catch (e: any) {
    flash('error', e.message || '保存向量模型配置失败')
    return false
  }
}

async function onEmbKeyBlur() {
  const val = String(embConfig.value.key ?? '')
  if (val === '***') return
  if (showEmbKey.value && val === revealedEmbKeyValue.value) return
  if (val.trim() === '') {
    if (embKeyConfigured.value) {
      embConfig.value.key = '***'
      showEmbKey.value = false
      flash('error', '留空不会清空已有密钥；如需删除请点「清除密钥」')
    }
    return
  }
  await saveEmbeddingPatch({ key: val.trim() }, val.trim())
}

async function clearEmbKey() {
  if (!window.confirm('确认清除已保存的向量模型 API 密钥？')) return
  const ok = await saveEmbeddingPatch({ clear_key: true }, '')
  if (ok) {
    embKeyConfigured.value = false
    revealedEmbKeyValue.value = ''
    showEmbKey.value = false
    embConfig.value.key = ''
  }
}

async function toggleShowEmbKey() {
  if (showEmbKey.value) {
    showEmbKey.value = false
    if (embKeyConfigured.value) embConfig.value.key = '***'
    return
  }
  revealingEmbKey.value = true
  try {
    const res = await revealEmbeddingKey()
    embKeyConfigured.value = res.configured
    revealedEmbKeyValue.value = res.value
    if (res.configured) embConfig.value.key = res.value
    showEmbKey.value = true
  } catch (e: any) {
    flash('error', e.message || '读取向量模型密钥失败')
  } finally {
    revealingEmbKey.value = false
  }
}

async function handleFetchEmbModels() {
  fetchingEmbModels.value = true
  embModelNote.value = ''
  try {
    const res = await fetchEmbeddingModels({
      base_url: embConfig.value.base_url,
      key: embConfig.value.key,
    })
    embModelFetchOk.value = res.ok
    if (res.ok) {
      embModelOptions.value = res.models
      rerankModelOptions.value = res.rerank_models?.length ? res.rerank_models : res.models
      embModelManual.value = false
      embModelNote.value = `已获取 ${res.count} 个模型 · ${res.note}`
    } else {
      embModelNote.value = res.note || '获取失败，请检查接口地址与密钥'
    }
  } catch (e: any) {
    embModelFetchOk.value = false
    embModelNote.value = `获取失败: ${e.message}`
  } finally {
    fetchingEmbModels.value = false
  }
}

async function handleResyncEmbeddingIndex() {
  syncingEmbIndex.value = true
  try {
    const stats = await syncAgentRetrievalIndex()
    await loadEmbeddingData()
    flash('ok', `索引已同步：更新 ${stats.indexed} 条，共 ${stats.total} 条`)
  } catch (e: any) {
    flash('error', e.message || '重建向量索引失败')
  } finally {
    syncingEmbIndex.value = false
  }
}

async function loadConfigData() {
  loadingConfig.value = true
  loadError.value = ''
  try {
    const [presetsRes, cfgRes, hlRes] = await Promise.all([
      api.getPresets(),
      api.getConfig(),
      api.getSourceHealth(10).catch(() => null),
    ])
    providers.value = presetsRes.providers
    if (presetsRes.cities?.length) {
      cityPresets.value = presetsRes.cities.map(c => c.name)
    }
    configSections.value = cfgRes.sections
    configSources.value = cfgRes.sources || {}
    keyConfigured.value = cfgRes.sections?.llm?.key === '***'
    if (hlRes?.sources) {
      const m: Record<string, SourceHealthItem> = {}
      for (const s of hlRes.sources) m[s.name] = s
      healthMap.value = m
    }
  } catch (e: any) {
    loadError.value = e.message || '无法加载配置'
  } finally {
    loadingConfig.value = false
  }
}

function isSourceEnabled(rowStr: string) {
  const parts = (rowStr || '').split('|')
  return parts.length >= 2 && parts[1].trim().toLowerCase() === 'on'
}

async function toggleSource(name: string) {
  const cur = configSources.value[name] || ''
  const parts = cur.split('|')
  if (parts.length >= 3) {
    const isCurrentlyOn = parts[1].trim().toLowerCase() === 'on'
    parts[1] = isCurrentlyOn ? 'off' : 'on '
    const nextRow = parts.join('|')
    configSources.value[name] = nextRow
    await savePatch({}, { [name]: nextRow })
  }
}

async function handleTestPush() {
  testing.value = true
  testResult.value = null
  try {
    const res = await api.testPush({
      channel: testChannel.value,
      fields: channelFields(),
    })
    testResult.value = res
  } catch (e: any) {
    testResult.value = { ok: false, err: e.message }
  } finally {
    testing.value = false
  }
}

function channelFields(): Record<string, string> {
  const keys = currentChannelKeys.value
  if (!keys) return {}
  return {
    [keys.url]: testWebhook.value.trim(),
    [keys.secret]: testSecret.value.trim(),
  }
}

async function loadChannelValues() {
  const keys = currentChannelKeys.value
  const ch = testChannel.value
  testResult.value = null
  savedChannelOk.value = false
  loadingChannel.value = true
  try {
    if (!keys) {
      testWebhook.value = ''
      testSecret.value = ''
      return
    }
    const [urlRes, secretRes] = await Promise.all([
      api.revealSecret('push', keys.url),
      api.revealSecret('push', keys.secret),
    ])
    if (ch !== testChannel.value) return
    testWebhook.value = urlRes.configured ? urlRes.value : ''
    testSecret.value = secretRes.configured ? secretRes.value : ''
  } catch {
    if (ch === testChannel.value) {
      testWebhook.value = ''
      testSecret.value = ''
    }
  } finally {
    if (ch === testChannel.value) loadingChannel.value = false
  }
}

async function handleSaveChannel() {
  const keys = currentChannelKeys.value
  if (!keys) return
  savingChannel.value = true
  savedChannelOk.value = false
  try {
    const res = await api.updateConfig({ push: channelFields() })
    await applyServerConfigResponse(res)
    savedChannelOk.value = true
    flash('ok', '渠道凭据已保存')
    if (savedTimer) clearTimeout(savedTimer)
    savedTimer = window.setTimeout(() => { savedChannelOk.value = false }, 2000)
  } catch (e: any) {
    testResult.value = { ok: false, err: `保存失败: ${e.message}` }
    flash('error', e.message || '保存失败')
  } finally {
    savingChannel.value = false
  }
}

watch(testChannel, loadChannelValues)

async function toggleShowKey() {
  if (showKey.value) {
    showKey.value = false
    if (keyConfigured.value) configSections.value.llm.key = '***'
    return
  }
  revealingKey.value = true
  try {
    const res = await api.revealSecret()
    keyConfigured.value = res.configured
    revealedKeyValue.value = res.value
    if (res.configured) configSections.value.llm.key = res.value
    showKey.value = true
  } catch (e: any) {
    flash('error', e.message || '读取密钥失败（请先解锁写保护）')
  } finally {
    revealingKey.value = false
  }
}

onMounted(async () => {
  await Promise.all([loadConfigData(), loadEmbeddingData()])
  loadChannelValues()
})

onUnmounted(() => {
  if (flashTimer) clearTimeout(flashTimer)
  if (savedTimer) clearTimeout(savedTimer)
})
</script>
