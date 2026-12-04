<template>
  <div class="mx-auto max-w-[880px] px-4 pb-24 pt-5 sm:px-6">
    <!-- 面包屑（纯指示，无假交互） -->
    <nav class="flex items-center gap-1.5 text-[12px] text-muted" aria-label="当前位置">
      <span>首页</span>
      <ChevronRight class="text-muted-soft" :size="12" />
      <span>城市</span>
      <ChevronRight class="text-muted-soft" :size="12" />
      <span class="font-medium text-ink">{{ data?.city || city }}</span>
    </nav>

    <!-- 城市大标题 + 快捷动作 -->
    <div class="mt-4 flex flex-wrap items-start justify-between gap-4">
      <div class="flex items-start gap-3">
        <div class="mt-1 flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-full border border-hairline bg-surface-soft">
          <MapPin class="text-ink" :size="16" />
        </div>
        <div class="min-w-0">
          <h1 class="text-[26px] font-semibold leading-tight tracking-tight text-ink">
            {{ data?.city || city }}
          </h1>
          <p class="mt-1 text-[13px] leading-relaxed text-muted">
            {{ summaryLine }}
          </p>
        </div>
      </div>

      <!-- 订阅、导入与行程动作条 -->
      <div class="flex flex-wrap items-center gap-2">
        <button
          @click="openAutoCombo"
          :disabled="!data?.has_data"
          class="tactile-button inline-flex items-center gap-1.5 rounded-full bg-ink px-3 py-1.5 text-[12px] font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-40"
        >
          <Sparkles :size="13" />
          <span>一键排周末行程</span>
        </button>

        <button
          @click="importOpen = true"
          class="tactile-button inline-flex items-center gap-1 rounded-full border border-hairline bg-white px-2.5 py-1.5 text-[12px] text-ink transition-colors hover:border-ink/25"
          title="粘贴网页链接或小红书/公众号活动文案导入"
        >
          <Plus :size="13" />
          <span>导入活动</span>
        </button>

        <button
          @click="subOpen = true"
          class="tactile-button inline-flex items-center gap-1 rounded-full border border-hairline bg-white px-2.5 py-1.5 text-[12px] text-muted transition-colors hover:border-ink/25 hover:text-ink"
          title="订阅日历 (.ics) 或 RSS 源"
        >
          <Rss :size="13" />
          <span>订阅</span>
        </button>
      </div>
    </div>

    <!-- 筛选区 -->
    <div class="mt-5 space-y-2.5">
      <!-- 品类胶囊（始终可见） -->
      <div class="flex items-center gap-2 overflow-x-auto pb-1 sm:flex-wrap sm:overflow-visible sm:pb-0">
        <button
          v-for="cat in categories"
          :key="cat.id"
          @click="selectedCategory = cat.id"
          class="tactile-button flex-shrink-0 whitespace-nowrap rounded-full px-3 py-1.5 text-[12px] font-medium transition-colors"
          :class="selectedCategory === cat.id
            ? 'bg-ink text-white'
            : 'border border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
        >
          {{ cat.label }}
        </button>
      </div>

      <!-- 搜索 + 移动端筛选开关 + 清空 + 刷新 -->
      <div class="flex flex-wrap items-center gap-2">
        <div class="relative min-w-[180px] flex-1 sm:max-w-[260px]">
          <Search class="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted" :size="13" />
          <input
            v-model="searchKeyword"
            type="text"
            placeholder="搜索活动名 / 场馆 / 看点..."
            class="field py-1.5 pl-8 pr-7"
          />
          <button
            v-if="searchKeyword"
            @click="searchKeyword = ''"
            aria-label="清空搜索"
            class="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-muted hover:text-ink"
          >
            <X :size="12" />
          </button>
        </div>

        <button
          @click="mobileFiltersOpen = !mobileFiltersOpen"
          class="tactile-button inline-flex items-center gap-1 rounded-full border px-3 py-1.5 text-[12px] sm:hidden"
          :class="activeExtraFilterCount > 0 ? 'border-ink bg-ink text-white' : 'border-hairline bg-white text-muted'"
        >
          <SlidersHorizontal :size="12" />
          <span>筛选{{ activeExtraFilterCount > 0 ? ` (${activeExtraFilterCount})` : '' }}</span>
        </button>

        <select
          v-model="sortMode"
          aria-label="排序方式"
          class="field w-auto py-1.5 pr-7 text-[12px]"
        >
          <option value="default">默认排序</option>
          <option value="price_asc">价格最低优先</option>
          <option value="ending_soon">即将结束优先</option>
        </select>

        <button
          v-if="hasAnyFilter"
          @click="resetAllFilters"
          class="tactile-button rounded-full border border-hairline bg-surface-soft px-2.5 py-1.5 text-[11px] text-muted hover:text-ink"
        >
          清除筛选
        </button>

        <button
          @click="loadData"
          :disabled="loading"
          title="刷新情报"
          class="tactile-button ml-auto inline-flex flex-shrink-0 items-center justify-center rounded-full border border-hairline bg-white p-2 text-muted transition-colors hover:border-ink/25 hover:text-ink disabled:opacity-50"
        >
          <RefreshCw :class="{ 'animate-spin': loading }" :size="14" />
        </button>
      </div>

      <!-- 次要筛选：桌面端常显，移动端折叠至「筛选」抽屉 -->
      <div :class="mobileFiltersOpen ? 'block space-y-2.5 pt-1' : 'hidden sm:block sm:space-y-2.5'">
        <!-- 行政区筛选 -->
        <div v-if="districtOptions.length" class="flex flex-wrap items-center gap-1.5">
          <span class="text-[11px] text-muted-soft">区域</span>
          <button
            @click="selectedDistrict = null"
            class="tactile-button rounded-full border px-2.5 py-1 text-[12px] transition-colors"
            :class="!selectedDistrict
              ? 'border-ink bg-ink font-medium text-white'
              : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
          >
            全城
          </button>
          <button
            v-for="d in districtOptions"
            :key="d.name"
            @click="selectedDistrict = selectedDistrict === d.name ? null : d.name"
            class="tactile-button rounded-full border px-2.5 py-1 text-[12px] transition-colors"
            :class="selectedDistrict === d.name
              ? 'border-ink bg-ink font-medium text-white'
              : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
          >
            {{ d.name }}
            <span class="ml-0.5 text-[10px] opacity-65">{{ d.count }}</span>
          </button>
        </div>

        <!-- 票价 + 偏好开关 -->
        <div class="flex flex-wrap items-center gap-2">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="text-[11px] text-muted-soft">票价</span>
            <button
              v-for="t in priceTiers"
              :key="t.id"
              @click="selectedPriceTier = selectedPriceTier === t.id ? null : t.id"
              class="tactile-button rounded-full border px-2.5 py-1 text-[12px] transition-colors"
              :class="selectedPriceTier === t.id
                ? 'border-ink bg-ink font-medium text-white'
                : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
            >
              {{ t.label }}
            </button>
          </div>

          <button
            @click="onlyEndingSoon = !onlyEndingSoon"
            class="tactile-button inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] transition-colors"
            :class="onlyEndingSoon
              ? 'border-accent/40 bg-accent-soft font-medium text-accent'
              : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
          >
            <span class="h-1.5 w-1.5 rounded-full" :class="onlyEndingSoon ? 'bg-accent' : 'bg-hairline'"></span>
            即将结束
          </button>

          <button
            @click="onlyGoods = !onlyGoods"
            class="tactile-button inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] transition-colors"
            :class="onlyGoods
              ? 'border-accent-amber/40 bg-accent-amber/10 font-medium text-accent-amber'
              : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
          >
            <span class="h-1.5 w-1.5 rounded-full" :class="onlyGoods ? 'bg-accent-amber' : 'bg-hairline'"></span>
            有周边物料
          </button>

          <button
            @click="indoorFirst = !indoorFirst"
            class="tactile-button inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] transition-colors"
            :class="indoorFirst
              ? 'border-accent-blue/40 bg-accent-blue/10 font-medium text-accent-blue'
              : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
            title="雨天时优先把室内场馆/沙龙排到前面"
          >
            <CloudRain :size="12" />
            <span>室内优先</span>
          </button>

          <button
            @click="onlyWanted = !onlyWanted"
            class="tactile-button inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] transition-colors"
            :class="onlyWanted
              ? 'border-accent-amber/40 bg-accent-amber/10 font-medium text-accent-amber'
              : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
          >
            <Star :size="11" />
            <span>仅看想去 ({{ wantedCountInCity }})</span>
          </button>

          <button
            v-if="hiddenCountInCity > 0"
            @click="restoreHidden"
            class="text-[11px] text-muted-soft underline-offset-2 hover:text-ink hover:underline"
          >
            恢复已隐藏 ({{ hiddenCountInCity }})
          </button>
        </div>
      </div>
    </div>

    <!-- 雨天提示条 -->
    <div
      v-if="firstWeekendRainTip"
      class="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-accent-blue/25 bg-accent-blue/5 px-3.5 py-2.5 text-[12px] text-ink"
    >
      <div class="flex items-center gap-2">
        <CloudRain class="text-accent-blue" :size="14" />
        <span>本周末预报有雨（{{ data?.weekends?.[0]?.weather?.summary }}），{{ firstWeekendRainTip }}</span>
      </div>
      <button
        v-if="!indoorFirst"
        @click="indoorFirst = true"
        class="text-[11px] font-medium text-accent-blue hover:underline"
      >
        开启室内优先排序
      </button>
    </div>

    <!-- 子视图切换（显示过滤后的真实条数） -->
    <div v-if="data?.has_data" class="mt-5 flex items-center gap-1 overflow-x-auto border-b border-hairline pb-2">
      <button
        v-for="sub in subTabs"
        :key="sub.id"
        @click="activeSubTab = sub.id"
        class="tactile-button inline-flex flex-shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 py-1.5 text-[12px] transition-colors"
        :class="activeSubTab === sub.id
          ? 'bg-ink font-semibold text-white'
          : 'text-muted hover:text-ink'"
      >
        <span>{{ sub.tabLabel || sub.label }}</span>
        <span
          class="rounded-full px-1.5 text-[10px] font-medium leading-4"
          :class="activeSubTab === sub.id ? 'bg-white/20 text-white' : 'bg-surface-subtle text-muted'"
        >
          {{ sub.filteredCount }}
        </span>
      </button>
    </div>

    <!-- 加载中 -->
    <div v-if="loading" class="py-24 text-center">
      <div class="inline-block h-5 w-5 animate-spin rounded-full border-2 border-ink border-t-transparent"></div>
      <p class="mt-3 text-[12px] text-muted">正在加载活动情报...</p>
    </div>

    <!-- 错误态（区别于空状态） -->
    <div v-else-if="loadError" class="my-12 rounded-2xl border border-accent/30 bg-accent-soft p-6 text-center">
      <p class="text-[14px] font-medium text-accent">加载「{{ city }}」活动失败：{{ loadError }}</p>
      <button
        @click="loadData"
        class="mt-3 rounded-xl bg-white px-4 py-2 text-[12px] font-medium text-ink shadow-sm hover:opacity-90"
      >
        重新加载
      </button>
    </div>

    <!-- 冷启动空库引导 -->
    <div v-else-if="data && data.has_data === false" class="my-8 rounded-2xl border border-hairline bg-surface-soft p-6">
      <h2 class="text-[16px] font-semibold text-ink">「{{ data.city }}」还没有活动数据</h2>
      <p class="mt-1 text-[13px] text-muted">首次使用或切换新城市后，按下面 3 步即可开始发现本周末好去处：</p>
      <div class="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div class="rounded-xl border border-hairline bg-white p-3.5 text-[12px]">
          <div class="font-semibold text-ink">1. 确认目标城市</div>
          <p class="mt-1 text-muted">当前已选「{{ data.city }}」，支持右上角随时切换 13 座预设城市。</p>
        </div>
        <div class="rounded-xl border border-hairline bg-white p-3.5 text-[12px]">
          <div class="font-semibold text-ink">2. 配置模型网关</div>
          <p class="mt-1 text-muted">在「配置渠道」填入 DeepSeek / OpenAI 等 Key（也可纯跑免费 JSON 源）。</p>
          <button @click="$emit('navigate', 'settings')" class="mt-2 font-medium text-accent-blue hover:underline">
            去配置渠道 →
          </button>
        </div>
        <div class="rounded-xl border border-hairline bg-white p-3.5 text-[12px]">
          <div class="font-semibold text-ink">3. 触发首次采集</div>
          <p class="mt-1 text-muted">采集并建立 SQLite 差分基线，支持一键跳转到运行日志查看进度。</p>
          <button
            @click="triggerCityRunNow"
            :disabled="triggeringRun"
            class="mt-2 rounded-lg bg-ink px-3 py-1 font-medium text-white hover:opacity-90 disabled:opacity-50"
          >
            {{ triggeringRun ? '触发中…' : `立即采集 ${data.city}` }}
          </button>
        </div>
      </div>
      <div class="mt-4 flex flex-wrap items-center gap-3 text-[12px] text-muted">
        <span>或者只想快速记几场看到的活动？</span>
        <button @click="importOpen = true" class="font-medium text-ink underline underline-offset-2">
          粘贴链接 / 小红书文案手动导入
        </button>
      </div>
    </div>

    <!-- 筛选后无结果 -->
    <div v-else-if="filteredEvents.length === 0" class="py-20 text-center">
      <p class="text-[13px] text-muted">当前筛选条件下没有匹配的活动</p>
      <button
        v-if="hasAnyFilter"
        @click="resetAllFilters"
        class="mt-3 rounded-xl border border-hairline bg-white px-4 py-1.5 text-[12px] font-medium text-ink hover:border-ink/30"
      >
        清除全部筛选条件
      </button>
    </div>

    <!-- 日期分组列表 -->
    <div v-else class="mt-2">
      <section v-for="group in displayGroups" :key="group.key" class="pt-6">
        <!-- 分组头 -->
        <div class="mb-1 flex flex-wrap items-baseline gap-2">
          <h2 class="text-[15px] font-semibold tracking-tight text-ink">{{ group.title }}</h2>
          <span v-if="group.subtitle" class="text-[13px] text-muted">{{ group.subtitle }}</span>
          <span
            v-if="group.weather"
            class="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px]"
            :class="group.weather.rainy ? 'border-accent-blue/30 bg-accent-blue/10 text-accent-blue' : 'border-hairline bg-surface-soft text-muted'"
          >
            {{ group.weather.summary }}
          </span>
          <span class="ml-auto text-[11px] text-muted-soft">{{ group.items.length }} 场</span>
        </div>

        <!-- 行列表 -->
        <ul class="divide-y divide-hairline">
          <li v-for="ev in group.items" :key="eventKey(ev)" class="py-5">
            <div class="flex gap-4">
              <!-- 缩略图 -->
              <div
                class="relative flex h-[88px] w-[88px] flex-shrink-0 items-center justify-center overflow-hidden rounded-xl sm:h-[110px] sm:w-[110px]"
                :class="thumbClass(ev.genre || 'other')"
              >
                <img
                  v-if="showCover(ev)"
                  :src="ev.cover_url"
                  :alt="ev.name"
                  loading="lazy"
                  referrerpolicy="no-referrer"
                  @error="markCoverBroken(ev)"
                  class="h-full w-full object-cover"
                />
                <span v-else class="text-[18px] font-semibold tracking-tight opacity-60">
                  {{ categoryInitial(ev.genre || 'other') }}
                </span>
              </div>

              <!-- 右侧内容 -->
              <div class="min-w-0 flex-1">
                <!-- 标签 chips -->
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="rounded-md border border-hairline bg-surface-soft px-1.5 py-0.5 text-[10px] font-medium text-muted">
                    {{ getCategoryName(ev.genre || 'other') }}
                  </span>
                  <span v-if="ev.district" class="rounded-md border border-hairline bg-white px-1.5 py-0.5 text-[10px] font-medium text-ink">
                    {{ ev.district }}
                  </span>
                  <span v-if="ev.indoor === true" class="rounded-md border border-hairline bg-surface-soft px-1.5 py-0.5 text-[10px] text-muted">
                    室内
                  </span>
                  <span v-else-if="ev.indoor === false" class="rounded-md border border-accent-amber/30 bg-accent-amber/10 px-1.5 py-0.5 text-[10px] text-accent-amber">
                    户外
                  </span>
                  <span v-if="ev.price_tier === 'free'" class="rounded-md border border-accent-green/30 bg-accent-green/10 px-1.5 py-0.5 text-[10px] font-medium text-accent-green">
                    免费
                  </span>
                  <span v-if="hasTag(ev, 'ending_soon')" class="rounded-md border border-accent/30 bg-accent-soft px-1.5 py-0.5 text-[10px] font-medium text-accent">
                    即将结束
                  </span>
                  <span v-if="hasTag(ev, 'new')" class="rounded-md border border-accent-blue/30 bg-accent-blue/10 px-1.5 py-0.5 text-[10px] font-medium text-accent-blue">
                    新发现
                  </span>
                  <span v-if="ev.this_weekend && !group.isWeekendBucket" class="rounded-md border border-hairline bg-surface-soft px-1.5 py-0.5 text-[10px] font-medium text-muted">
                    本周末可去
                  </span>
                  <span v-if="ev.has_goods === true" class="rounded-md border border-accent-amber/30 bg-accent-amber/10 px-1.5 py-0.5 text-[10px] font-medium text-accent-amber">
                    周边
                  </span>
                  <span v-if="ev.source" class="text-[10px] lowercase text-muted-soft">
                    {{ ev.source }}
                  </span>
                </div>

                <!-- 标题 -->
                <a
                  v-if="ev.url"
                  :href="ev.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="mt-1.5 block text-[17px] font-semibold leading-snug tracking-tight text-ink hover:underline"
                >
                  {{ ev.name }}
                </a>
                <h3 v-else class="mt-1.5 text-[17px] font-semibold leading-snug tracking-tight text-ink">
                  {{ ev.name }}
                </h3>

                <!-- 一句话描述 -->
                <p class="mt-1 truncate text-[13px] leading-relaxed text-muted">
                  {{ ev.note || ev.venue || '暂无更多说明' }}
                </p>

                <!-- 元信息：时间 + 个人标记/分享/行程 -->
                <div class="mt-2 flex flex-wrap items-center justify-between gap-2 text-[13px] text-muted">
                  <div class="flex items-center gap-1.5">
                    <Clock class="flex-shrink-0 text-muted-soft" :size="13" />
                    <span>{{ dateRange(ev) }}</span>
                  </div>

                  <div class="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <button
                      @click="toggleUserState(ev, 'want')"
                      class="inline-flex items-center gap-0.5 rounded-lg border px-2 py-0.5 transition-colors"
                      :class="getUserState(ev) === 'want'
                        ? 'border-accent-amber/40 bg-accent-amber/10 font-medium text-accent-amber'
                        : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
                      title="收藏到想去清单"
                    >
                      <Star :size="11" />
                      <span>{{ getUserState(ev) === 'want' ? '已想去' : '想去' }}</span>
                    </button>
                    <button
                      @click="toggleUserState(ev, 'done')"
                      class="inline-flex items-center gap-0.5 rounded-lg border px-2 py-0.5 transition-colors"
                      :class="getUserState(ev) === 'done'
                        ? 'border-accent-green/40 bg-accent-green/10 font-medium text-accent-green'
                        : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
                      title="标记为已参加"
                    >
                      <Check :size="11" />
                      <span>已去</span>
                    </button>
                    <button
                      @click="toggleUserState(ev, 'hidden')"
                      class="inline-flex items-center rounded-lg border border-hairline bg-white px-1.5 py-0.5 text-muted-soft transition-colors hover:border-accent/30 hover:text-accent"
                      title="隐藏此活动"
                    >
                      <EyeOff :size="11" />
                    </button>
                    <button
                      @click="shareSingleEvent(ev)"
                      class="inline-flex items-center gap-0.5 rounded-lg border border-hairline bg-white px-2 py-0.5 text-muted transition-colors hover:border-ink/25 hover:text-ink"
                      title="复制单场分享文案"
                    >
                      <Share2 :size="11" />
                      <span>分享</span>
                    </button>
                    <a
                      v-if="ev.id"
                      :href="api.eventCalendarUrl(ev.id)"
                      :download="`event-${ev.id}.ics`"
                      class="inline-flex items-center gap-1 rounded-lg border border-hairline bg-white px-2 py-0.5 text-muted transition-colors hover:border-ink/25 hover:text-ink"
                      title="下载该活动的 .ics 日历文件"
                    >
                      <CalendarPlus :size="11" />
                      <span>加日历</span>
                    </a>
                    <button
                      v-if="ev.id"
                      @click="toggleSelect(ev.id)"
                      class="inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 transition-colors"
                      :class="isSelected(ev.id)
                        ? 'border-ink bg-ink font-medium text-white'
                        : 'border-hairline bg-white text-muted hover:border-ink/25 hover:text-ink'"
                    >
                      <Check v-if="isSelected(ev.id)" :size="11" />
                      <Plus v-else :size="11" />
                      <span>{{ isSelected(ev.id) ? '已入行程' : '加入行程' }}</span>
                    </button>
                  </div>
                </div>

                <!-- 元信息：地点 + 高德地图 + 价格 -->
                <div class="mt-1.5 flex items-center gap-1.5 text-[13px]">
                  <MapPin class="flex-shrink-0 text-muted-soft" :size="13" />
                  <span class="truncate text-muted">{{ ev.venue || '未指定场馆 / 线上' }}</span>
                  <a
                    v-if="ev.map_url"
                    :href="ev.map_url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="inline-flex flex-shrink-0 items-center gap-0.5 rounded px-1.5 py-0.5 text-[11px] text-accent-blue hover:bg-accent-blue/10"
                    title="在高德地图中查看位置"
                  >
                    <Navigation :size="10" />
                    <span>地图</span>
                  </a>
                  <span class="ml-auto flex-shrink-0 pl-3 text-[13px] font-semibold" :class="priceClass(ev)">
                    {{ priceLabel(ev) }}
                  </span>
                </div>
              </div>
            </div>
          </li>
        </ul>
      </section>
    </div>

    <!-- 底部悬浮行程工具条（可展开管理已选） -->
    <div
      v-if="selectedIds.length > 0"
      class="fixed bottom-5 left-1/2 z-40 w-max max-w-[92vw] -translate-x-1/2 rounded-2xl border border-hairline bg-ink px-4 py-2.5 text-white shadow-lg"
    >
      <div v-if="basketExpanded" class="mb-2 max-h-40 space-y-1.5 overflow-y-auto border-b border-white/15 pb-2 text-[11px]">
        <div
          v-for="ev in selectedEventObjects"
          :key="ev.id"
          class="flex items-center justify-between gap-3"
        >
          <span class="truncate">{{ ev.name }}</span>
          <button @click="ev.id && removeSelected(ev.id)" class="flex-shrink-0 text-white/70 hover:text-white">
            移除
          </button>
        </div>
      </div>
      <div class="flex items-center gap-3">
        <button @click="basketExpanded = !basketExpanded" class="text-[12px] font-medium hover:underline">
          已选 {{ selectedIds.length }}/4 场 {{ basketExpanded ? '▾' : '▴' }}
        </button>
        <button
          @click="openSelectedCombo"
          class="rounded-full bg-white px-3 py-1 text-[12px] font-semibold text-ink transition-opacity hover:opacity-90"
        >
          生成约伴行程卡
        </button>
        <button
          @click="selectedIds = []; basketExpanded = false"
          class="text-[11px] text-white/70 hover:text-white"
        >
          清空
        </button>
      </div>
    </div>

    <!-- 约伴行程卡弹窗 -->
    <ComboModal
      :open="comboOpen"
      :loading="comboLoading"
      :errorMsg="comboError"
      :plan="comboPlan"
      :canShuffle="comboMode === 'auto'"
      :day="comboDay"
      @close="comboOpen = false"
      @shuffle="shuffleAutoCombo"
      @change-day="onChangeComboDay"
      @remove-item="onRemoveComboItem"
    />

    <!-- 订阅弹窗 -->
    <SubscribeModal
      :open="subOpen"
      :city="city"
      :genre="selectedCategory"
      :genreLabel="labelOf(selectedCategory)"
      :district="selectedDistrict"
      :priceTier="selectedPriceTier"
      :weekendOnly="activeSubTab.startsWith('w')"
      :indoorOnly="indoorFirst"
      @close="subOpen = false"
    />

    <!-- 一键导入活动弹窗 -->
    <ImportEventModal
      :open="importOpen"
      :city="city"
      @close="importOpen = false"
      @imported="onImported"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onActivated, watch } from 'vue'
import {
  CalendarPlus, Check, ChevronRight, Clock, CloudRain, EyeOff, MapPin,
  Navigation, Plus, RefreshCw, Rss, Search, Share2, SlidersHorizontal,
  Sparkles, Star, X,
} from 'lucide-vue-next'
import ComboModal from '../components/ComboModal.vue'
import SubscribeModal from '../components/SubscribeModal.vue'
import ImportEventModal from '../components/ImportEventModal.vue'
import {
  api, copyTextSafe, type GroupedEventsResponse, type EventItem,
  type WeekendWeather, type ComboPlanResponse,
} from '../api/client'

const props = defineProps<{
  city: string
  taskStatus?: any
  dataVersion?: number
}>()

const emit = defineEmits<{
  (e: 'navigate', tab: string): void
  (e: 'toast', msg: string, kind?: 'info' | 'ok' | 'error'): void
  (e: 'task-finished'): void
  (e: 'data-mutated'): void
}>()

const loading = ref(false)
const loadError = ref('')
const data = ref<GroupedEventsResponse | null>(null)
const triggeringRun = ref(false)

const selectedCategory = ref('ALL')
const selectedDistrict = ref<string | null>(null)
const selectedPriceTier = ref<string | null>(null)
const onlyEndingSoon = ref(false)
const priceTiers = ref<Array<{ id: string; label: string }>>([])
const onlyGoods = ref(false)
const indoorFirst = ref(false)
const onlyWanted = ref(false)
const sortMode = ref<'default' | 'price_asc' | 'ending_soon'>('default')
const searchKeyword = ref('')
const activeSubTab = ref('all')
const mobileFiltersOpen = ref(false)

const brokenCovers = ref<Record<string, boolean>>({})
const subOpen = ref(false)
const importOpen = ref(false)

// 个人状态 (localStorage 持久化)
const USER_STATE_KEY = 'radar_user_states_v1'
type UserMark = 'want' | 'done' | 'hidden'
const userStates = ref<Record<string, UserMark>>(loadUserStates())

function loadUserStates(): Record<string, UserMark> {
  try {
    const raw = window.localStorage.getItem(USER_STATE_KEY)
    return raw ? JSON.parse(raw) : {}
  } catch {
    return {}
  }
}

function saveUserStates() {
  try {
    window.localStorage.setItem(USER_STATE_KEY, JSON.stringify(userStates.value))
  } catch {}
}

function stateKeyOf(ev: EventItem): string {
  return `${data.value?.city || props.city}|${ev.name_norm || ev.name}|${ev.start_date}`
}

function getUserState(ev: EventItem): UserMark | '' {
  return userStates.value[stateKeyOf(ev)] || ''
}

function toggleUserState(ev: EventItem, target: UserMark) {
  const k = stateKeyOf(ev)
  const next = { ...userStates.value }
  if (next[k] === target) {
    delete next[k]
  } else {
    next[k] = target
    if (target === 'hidden') {
      emit('toast', '已隐藏该活动，可在筛选区恢复', 'info')
    }
  }
  userStates.value = next
  saveUserStates()
}

function restoreHidden() {
  const prefix = `${data.value?.city || props.city}|`
  const next = { ...userStates.value }
  for (const [k, v] of Object.entries(next)) {
    if (k.startsWith(prefix) && v === 'hidden') {
      delete next[k]
    }
  }
  userStates.value = next
  saveUserStates()
  emit('toast', '已恢复本城隐藏的活动', 'ok')
}

// 行程勾选与弹窗
const selectedIds = ref<number[]>([])
const basketExpanded = ref(false)
const comboOpen = ref(false)
const comboLoading = ref(false)
const comboError = ref('')
const comboPlan = ref<ComboPlanResponse | null>(null)
const comboMode = ref<'auto' | 'manual'>('auto')
const comboOffset = ref(0)
const comboDay = ref('auto')

const genreLabels = ref<Record<string, string>>({})
const genreOrder = ref<string[]>([])

const categories = computed(() => {
  const pills = [{ id: 'ALL', label: '全部' }]
  for (const id of genreOrder.value) {
    pills.push({ id, label: genreLabels.value[id] || id })
  }
  return pills
})

const districtOptions = computed(() => data.value?.districts || [])

const activeExtraFilterCount = computed(() => {
  let n = 0
  if (selectedDistrict.value) n++
  if (selectedPriceTier.value) n++
  if (onlyEndingSoon.value) n++
  if (onlyGoods.value) n++
  if (indoorFirst.value) n++
  if (onlyWanted.value) n++
  return n
})

const hasAnyFilter = computed(() =>
  selectedCategory.value !== 'ALL'
  || activeExtraFilterCount.value > 0
  || Boolean(searchKeyword.value.trim())
  || sortMode.value !== 'default'
)

function resetAllFilters() {
  selectedCategory.value = 'ALL'
  selectedDistrict.value = null
  selectedPriceTier.value = null
  onlyEndingSoon.value = false
  onlyGoods.value = false
  indoorFirst.value = false
  onlyWanted.value = false
  sortMode.value = 'default'
  searchKeyword.value = ''
}

const firstWeekendRainTip = computed(() => {
  const w = data.value?.weekends?.[0]?.weather
  if (!w || !w.rainy) return ''
  return w.tip || '建议优先选择室内展馆或沙龙'
})

function eventKey(ev: EventItem) {
  return `${ev.id || ''}-${ev.name}-${ev.start_date}`
}

function showCover(ev: EventItem) {
  return Boolean(ev.cover_url) && !brokenCovers.value[ev.cover_url!]
}

function markCoverBroken(ev: EventItem) {
  if (ev.cover_url) {
    brokenCovers.value = { ...brokenCovers.value, [ev.cover_url]: true }
  }
}

function isSelected(id?: number) {
  return typeof id === 'number' && selectedIds.value.includes(id)
}

function toggleSelect(id: number) {
  if (selectedIds.value.includes(id)) {
    selectedIds.value = selectedIds.value.filter(x => x !== id)
    if (!selectedIds.value.length) basketExpanded.value = false
  } else {
    if (selectedIds.value.length >= 4) {
      emit('toast', '最多同时选择 4 场活动，请先取消 1 场', 'info')
      return
    }
    selectedIds.value = [...selectedIds.value, id]
  }
}

function removeSelected(id: number) {
  selectedIds.value = selectedIds.value.filter(x => x !== id)
  if (!selectedIds.value.length) basketExpanded.value = false
}

const selectedEventObjects = computed(() =>
  selectedIds.value
    .map(id => allEvents.value.find(e => e.id === id))
    .filter((x): x is EventItem => Boolean(x))
)

async function shareSingleEvent(ev: EventItem) {
  const lines = [
    `📌 ${ev.name}`,
    `📅 ${dateRange(ev)}`,
    ev.venue ? `📍 ${ev.district ? `${ev.district} · ` : ''}${ev.venue}` : '',
    `💰 ${priceLabel(ev)}`,
    ev.url ? `🔗 ${ev.url}` : '',
    ev.map_url ? `🗺️ ${ev.map_url}` : '',
  ].filter(Boolean)
  const ok = await copyTextSafe(lines.join('\n'))
  emit('toast', ok ? '活动分享文案已复制' : '复制失败，请手动复制链接', ok ? 'ok' : 'error')
}

async function openAutoCombo() {
  comboMode.value = 'auto'
  comboOffset.value = 0
  comboOpen.value = true
  await runComboPlan({
    city: props.city,
    district: selectedDistrict.value || undefined,
    genre: selectedCategory.value !== 'ALL' ? selectedCategory.value : undefined,
    day: comboDay.value === 'auto' ? undefined : comboDay.value,
    offset: 0,
  })
}

async function shuffleAutoCombo() {
  comboOffset.value += 1
  await runComboPlan({
    city: props.city,
    district: selectedDistrict.value || undefined,
    genre: selectedCategory.value !== 'ALL' ? selectedCategory.value : undefined,
    day: comboDay.value === 'auto' ? undefined : comboDay.value,
    offset: comboOffset.value,
  })
}

async function onChangeComboDay(day: string) {
  comboDay.value = day
  comboOffset.value = 0
  await runComboPlan({
    city: props.city,
    district: selectedDistrict.value || undefined,
    genre: selectedCategory.value !== 'ALL' ? selectedCategory.value : undefined,
    day: day === 'auto' ? undefined : day,
    offset: 0,
  })
}

async function openSelectedCombo() {
  comboMode.value = 'manual'
  comboOpen.value = true
  await runComboPlan({ city: props.city, event_ids: selectedIds.value })
}

async function onRemoveComboItem(id: number) {
  removeSelected(id)
  if (!selectedIds.value.length) {
    comboOpen.value = false
    return
  }
  await runComboPlan({ city: props.city, event_ids: selectedIds.value })
}

async function runComboPlan(payload: { city?: string; event_ids?: number[]; district?: string; offset?: number; day?: string; genre?: string }) {
  comboLoading.value = true
  comboError.value = ''
  try {
    comboPlan.value = await api.planCombo(payload)
  } catch (e: any) {
    comboError.value = e.message || '生成行程失败'
  } finally {
    comboLoading.value = false
  }
}

async function triggerCityRunNow() {
  triggeringRun.value = true
  try {
    await api.triggerRun({ city: props.city })
    emit('task-finished')
    emit('toast', `已启动「${props.city}」采集任务，正在前往任务中控`, 'ok')
    emit('navigate', 'console')
  } catch (e: any) {
    emit('toast', e.message || '启动采集失败', 'error')
  } finally {
    triggeringRun.value = false
  }
}

function onImported(count: number) {
  emit('toast', `成功导入 ${count} 条活动`, 'ok')
  emit('data-mutated')
  loadData()
}

function labelOf(genre: string) {
  return genreLabels.value[genre] || '其他'
}

async function loadGenres() {
  try {
    const res = await api.getPresets()
    if (res.genres && res.genres.length) {
      const map: Record<string, string> = {}
      const order: string[] = []
      for (const g of res.genres) {
        map[g.id] = g.label
        order.push(g.id)
      }
      genreLabels.value = map
      genreOrder.value = order
    }
  } catch {}
}

async function loadPriceTiers() {
  try {
    const res = await api.getPriceTiers()
    priceTiers.value = (res.tiers || []).filter(t => t.id !== 'unknown')
  } catch {}
}

async function loadData() {
  loading.value = true
  loadError.value = ''
  try {
    data.value = await api.getGroupedEvents(props.city)
    if (!subTabs.value.some(t => t.id === activeSubTab.value)) {
      activeSubTab.value = 'all'
    }
  } catch (e: any) {
    loadError.value = e.message || '加载活动数据失败'
  } finally {
    loading.value = false
  }
}

let lastSeenVersion = 0

watch(() => props.city, () => {
  selectedDistrict.value = null
  selectedIds.value = []
  basketExpanded.value = false
  loadData()
})

watch(() => props.dataVersion, (v) => {
  if (typeof v === 'number' && v > lastSeenVersion) {
    lastSeenVersion = v
    loadData()
  }
})

let catalogLoaded = false
let dataLoaded = false

function loadCatalogOnce() {
  if (catalogLoaded) return
  catalogLoaded = true
  loadGenres()
  loadPriceTiers()
}

onMounted(() => {
  loadCatalogOnce()
  if (!dataLoaded) {
    dataLoaded = true
    lastSeenVersion = props.dataVersion || 0
    loadData()
  }
})

onActivated(() => {
  loadCatalogOnce()
  if ((props.dataVersion || 0) > lastSeenVersion) {
    lastSeenVersion = props.dataVersion || 0
    loadData()
  }
})

const allEvents = computed(() => {
  if (!data.value) return []
  const list: EventItem[] = []
  data.value.weekends.forEach(w => list.push(...w.items))
  list.push(...data.value.longrun)
  list.push(...data.value.expo)
  list.push(...data.value.unplaced)
  const seen = new Set<string>()
  return list.filter(e => {
    const k = `${e.name}-${e.start_date}`
    if (seen.has(k)) return false
    seen.add(k)
    return true
  })
})

const wantedCountInCity = computed(() =>
  allEvents.value.filter(e => getUserState(e) === 'want').length
)

const hiddenCountInCity = computed(() =>
  allEvents.value.filter(e => getUserState(e) === 'hidden').length
)

const freeCount = computed(() => allEvents.value.filter(e => e.price_tier === 'free').length)

function matchesFilters(ev: EventItem) {
  const ust = getUserState(ev)
  if (ust === 'hidden') return false
  if (onlyWanted.value && ust !== 'want') return false
  if (selectedCategory.value !== 'ALL' && ev.genre !== selectedCategory.value) {
    return false
  }
  if (selectedDistrict.value && ev.district !== selectedDistrict.value) {
    return false
  }
  if (selectedPriceTier.value && ev.price_tier !== selectedPriceTier.value) {
    return false
  }
  if (onlyEndingSoon.value && !(ev.derived_tags || []).includes('ending_soon')) {
    return false
  }
  if (onlyGoods.value && ev.has_goods !== true) {
    return false
  }
  if (searchKeyword.value.trim()) {
    const q = searchKeyword.value.trim().toLowerCase()
    const text = `${ev.name} ${ev.venue} ${ev.district || ''} ${ev.note || ''}`.toLowerCase()
    if (!text.includes(q)) return false
  }
  return true
}

const subTabs = computed(() => {
  if (!data.value) return []
  const tabs: Array<{
    id: string
    label: string
    tabLabel?: string
    count: number
    filteredCount: number
    items: EventItem[]
    kind: string
    weather?: WeekendWeather | null
  }> = [
    {
      id: 'all',
      label: '全部',
      count: allEvents.value.length,
      filteredCount: allEvents.value.filter(matchesFilters).length,
      items: allEvents.value,
      kind: 'all',
    },
  ]
  data.value.weekends.forEach((w, idx) => {
    tabs.push({
      id: `w${idx}`,
      label: w.label,
      tabLabel: formatTabLabel(w.label),
      count: w.items.length,
      filteredCount: w.items.filter(matchesFilters).length,
      items: w.items,
      kind: 'weekend',
      weather: w.weather,
    })
  })
  if (data.value.longrun.length > 0) {
    tabs.push({
      id: 'longrun',
      label: '持续展出',
      count: data.value.longrun.length,
      filteredCount: data.value.longrun.filter(matchesFilters).length,
      items: data.value.longrun,
      kind: 'longrun',
    })
  }
  if (data.value.expo.length > 0) {
    tabs.push({
      id: 'expo',
      label: '博览会速览',
      count: data.value.expo.length,
      filteredCount: data.value.expo.filter(matchesFilters).length,
      items: data.value.expo,
      kind: 'expo',
    })
  }
  if (data.value.urgent.length > 0) {
    tabs.push({
      id: 'urgent',
      label: '临近截止',
      count: data.value.urgent.length,
      filteredCount: data.value.urgent.filter(matchesFilters).length,
      items: data.value.urgent,
      kind: 'urgent',
    })
  }
  return tabs
})

const currentTabEvents = computed(() => {
  const current = subTabs.value.find(s => s.id === activeSubTab.value)
  return current ? current.items : []
})

function extractMinPrice(ev: EventItem): number {
  if (ev.price_tier === 'free' || ev.is_free === true) return 0
  const m = (ev.price_text || '').match(/\d+(?:\.\d+)?/)
  return m ? parseFloat(m[0]) : 999999
}

function sortEvents(list: EventItem[]) {
  const arr = [...list]
  arr.sort((a, b) => {
    if (indoorFirst.value) {
      const ra = a.indoor === true ? 0 : a.indoor === null ? 1 : 2
      const rb = b.indoor === true ? 0 : b.indoor === null ? 1 : 2
      if (ra !== rb) return ra - rb
    }
    if (sortMode.value === 'price_asc') {
      return extractMinPrice(a) - extractMinPrice(b)
    }
    if (sortMode.value === 'ending_soon') {
      const ea = a.end_date || a.start_date || '9999-99-99'
      const eb = b.end_date || b.start_date || '9999-99-99'
      return ea.localeCompare(eb)
    }
    return 0
  })
  return arr
}

const filteredEvents = computed(() => sortEvents(currentTabEvents.value.filter(matchesFilters)))

const summaryLine = computed(() => {
  if (!data.value) return `正在汇总 ${props.city} 的周末活动情报`
  const parts = [
    `${data.value.total_active} 场活动`,
    `未来 ${data.value.window_days} 天`,
    `${freeCount.value} 场免费`,
  ]
  return `${parts.join(' · ')}　基准日 ${data.value.today}`
})

const displayGroups = computed(() => {
  const current = subTabs.value.find(s => s.id === activeSubTab.value)
  if (!current) return []

  if (current.kind === 'all') {
    const groups: Array<{ key: string; title: string; subtitle: string; weather?: WeekendWeather | null; items: EventItem[]; isWeekendBucket: boolean }> = []
    for (const w of data.value!.weekends) {
      const items = sortEvents(w.items.filter(matchesFilters))
      if (!items.length) continue
      const parsed = splitWeekendLabel(w.label)
      groups.push({ key: 'all-' + w.label, title: parsed.dates, subtitle: parsed.weekdays, weather: w.weather, items, isWeekendBucket: true })
    }
    const longrun = sortEvents(data.value!.longrun.filter(matchesFilters))
    if (longrun.length) {
      groups.push({ key: 'all-longrun', title: '持续展出', subtitle: '长档期活动 · 随时可去', items: longrun, isWeekendBucket: false })
    }
    const expo = sortEvents(data.value!.expo.filter(matchesFilters))
    if (expo.length) {
      groups.push({ key: 'all-expo', title: '博览会', subtitle: '行业展会速览', items: expo, isWeekendBucket: false })
    }
    const unplaced = sortEvents(data.value!.unplaced.filter(matchesFilters))
    if (unplaced.length) {
      groups.push({ key: 'all-unplaced', title: '其他', subtitle: '日期未归入周末', items: unplaced, isWeekendBucket: false })
    }
    return groups
  }

  if (current.kind === 'weekend') {
    const parsed = splitWeekendLabel(current.label)
    return [{
      key: current.id,
      title: parsed.dates,
      subtitle: parsed.weekdays,
      weather: current.weather,
      items: filteredEvents.value,
      isWeekendBucket: true,
    }]
  }
  if (current.kind === 'longrun') {
    return [{
      key: current.id,
      title: '持续展出',
      subtitle: '长档期活动 · 随时可去',
      items: filteredEvents.value,
      isWeekendBucket: false,
    }]
  }
  if (current.kind === 'expo') {
    return [{
      key: current.id,
      title: '博览会',
      subtitle: '行业展会速览',
      items: filteredEvents.value,
      isWeekendBucket: false,
    }]
  }
  return [{
    key: current.id,
    title: '临近截止',
    subtitle: '最近 3 天内截止，抓紧',
    items: filteredEvents.value,
    isWeekendBucket: false,
  }]
})

function weekdayCn(raw: string) {
  if (!raw) return ''
  if (raw.startsWith('周')) return raw.replace('周', '星期')
  return raw.length === 1 ? `星期${raw}` : raw
}

function formatTabLabel(label: string) {
  const first = (label || '').split(' · ')[0] || ''
  const md = (first.match(/(\d+)\/(\d+)/) || [])[0] || first
  const wd = (first.match(/（(.*?)）/) || [])[1] || ''
  return wd ? `${md} ${weekdayCn(wd).replace('星期', '周')}` : md
}

function splitWeekendLabel(label: string) {
  const parts = (label || '').split(' · ').filter(Boolean)
  if (parts.length === 0) return { dates: '本周末', weekdays: '' }

  const dates = parts.map(p => {
    const m = p.match(/(\d+)\/(\d+)/)
    return m ? `${Number(m[1])}月${Number(m[2])}日` : p.replace(/（.*?）/g, '')
  })
  const weekdays = parts
    .map(p => weekdayCn((p.match(/（(.*?)）/) || [])[1] || ''))
    .filter(Boolean)

  const today = data.value?.today || ''
  const todayMD = today.length >= 10 ? `${Number(today.slice(5, 7))}月${Number(today.slice(8, 10))}日` : ''
  const mappedDates = dates.map(d => (todayMD && d === todayMD ? '今天' : d))

  return {
    dates: mappedDates.join(' · '),
    weekdays: weekdays.join(' · '),
  }
}

function hasTag(ev: EventItem, tag: string) {
  return (ev.derived_tags || []).includes(tag)
}

function getCategoryName(cat: string) {
  return labelOf(cat)
}

function categoryInitial(genre: string) {
  const label = labelOf(genre)
  return label ? label.charAt(0) : '·'
}

function thumbClass(genre: string) {
  const palette: Record<string, string> = {
    anime: 'bg-gradient-to-br from-[#fdf0f4] to-[#f4dae3]',
    tech: 'bg-gradient-to-br from-[#eef1f6] to-[#dbe2ec]',
    expo: 'bg-gradient-to-br from-[#f6f1e6] to-[#eae0c9]',
    museum: 'bg-gradient-to-br from-[#f3ede7] to-[#e6d9cc]',
    concert: 'bg-gradient-to-br from-[#efeaf7] to-[#ddd2ee]',
    dance: 'bg-gradient-to-br from-[#eaf5f1] to-[#d3e8e0]',
    theater: 'bg-gradient-to-br from-[#f7ecec] to-[#efd8d8]',
    opera: 'bg-gradient-to-br from-[#f5f0e8] to-[#e8dcc8]',
    comedy: 'bg-gradient-to-br from-[#fdf3e8] to-[#f5e2cc]',
    market: 'bg-gradient-to-br from-[#f2f5ea] to-[#dfe8d2]',
    family: 'bg-gradient-to-br from-[#fff3ec] to-[#fce1cf]',
    festival: 'bg-gradient-to-br from-[#fdf1e6] to-[#f6e0c8]',
    sports: 'bg-gradient-to-br from-[#ecf3f8] to-[#d6e6f2]',
  }
  return palette[genre] || 'bg-surface-subtle'
}

function dateRange(ev: EventItem) {
  const start = formatDate(ev.start_date)
  const end = formatDate(ev.end_date)
  if (!start) return '时间待定'
  if (end && end !== start) return `${start} → ${end}`
  return start
}

function formatDate(iso: string) {
  if (!iso) return ''
  return iso.length >= 10 ? iso.substring(5) : iso
}

function priceLabel(ev: EventItem) {
  if (ev.price_tier === 'free') return '免费'
  if (!ev.price_text) return '待核实'
  return ev.price_text
}

function priceClass(ev: EventItem) {
  if (ev.price_tier === 'free') return 'text-accent-green'
  if (!ev.price_text) return 'font-normal text-muted-soft'
  return 'text-accent'
}
</script>
