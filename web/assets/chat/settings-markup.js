(function () {
// settings-markup.js —— 设置弹窗 HTML 模板（从 events-settings.js 拆出）
// 说明：只提供模板字符串；#settingsMask 的创建、角色属性、事件绑定与保存逻辑仍在 events-settings.js。

  const HD = 'role="button" tabindex="0" aria-expanded="false" data-i18n-' + 'aria-label="' + I18N.t("说明") + '"';

  const SETTINGS_MARKUP = `<div class="dlg settings-dlg" tabindex="-1">
    <div class="dlg-h"><span id="settingsTitle" data-i18n="设置">设置</span><span class="spacer"></span><button class="ghost" data-close="1" data-i18n="关闭">关闭</button></div>
    <div class="dlg-b">
      <div class="set-grid">
        <section class="set-mod" id="setPersonal">
          <h3 class="set-mod-title" data-i18n="个性化">个性化</h3>
          <div class="fld"><div class="help-label"><label data-i18n="名字">名字</label><span class="help-dot" ${HD} title="仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。" data-i18n-title="仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。">?</span></div><input id="sUserName" maxlength="20" data-i18n-placeholder="我" placeholder="我"></div>
          <div class="fld"><label data-i18n="头像">头像</label>
            <div class="rowline">
              <img id="sUserAvatarImg" class="av-preview" alt="">
              <button id="btnUserAvatar" type="button" data-i18n="上传…">上传…</button>
              <button id="btnUserAvatarReset" type="button" data-i18n="默认">默认</button>
              <input type="file" id="userAvatarFile" accept="image/*" hidden>
            </div>
          </div>
          <div class="fld"><div class="help-label"><label data-i18n="默认主题色">默认主题色</label><span class="help-dot" ${HD} title="模型卡没单独特配色时用这个；单个模型的配色在控制台「个性化设置」里改。" data-i18n-title="模型卡没单独特配色时用这个；单个模型的配色在控制台「个性化设置」里改。">?</span></div>
            <div class="rowline">
              <input id="sAccent" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
              <button id="sAccentAuto" data-i18n="恢复默认（白）">恢复默认（白）</button>
              <span class="hintx" style="margin:0" id="accentHint">未设置（白）</span>
            </div>
          </div>
          <div class="fld"><div class="help-label"><label data-i18n="默认强调色">默认强调色</label><span class="help-dot" ${HD} title="只影响有色的胶囊和按钮；未设置时用默认蓝色。" data-i18n-title="只影响有色的胶囊和按钮；未设置时用默认蓝色。">?</span></div>
            <div class="rowline">
              <input id="sAccentColor" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
              <button id="sAccentColorAuto" data-i18n="默认蓝色">默认蓝色</button>
              <span class="hintx" style="margin:0" id="accentColorHint">默认蓝色</span>
            </div>
          </div>
          <div class="fld"><div class="help-label"><label data-i18n="背景图">背景图</label><span class="help-dot" ${HD} title="全局默认聊天背景；模型卡单独设置的背景优先，未设置时用这里的兜底图。" data-i18n-title="全局默认聊天背景；模型卡单独设置的背景优先，未设置时用这里的兜底图。">?</span></div>
            <div class="rowline bg-row">
              <img id="sBgImage" class="bg-preview" alt="">
              <button id="btnBgImage" type="button" data-i18n="上传…">上传…</button>
              <button id="btnBgImageReset" type="button" data-i18n="清除">清除</button>
              <input type="file" id="bgImageFile" accept="image/*" hidden>
            </div>
            <div class="hintx" id="sBgHint">未设置：使用主题渐变</div>
          </div>
        </section>

        <section class="set-mod" id="setFiles">
          <h3 class="set-mod-title" data-i18n="文件选取">文件选取</h3>
          <div class="fld"><div class="help-label"><label data-i18n="llama.cpp 可执行文件">llama.cpp 可执行文件</label><span class="help-dot" ${HD} title="留空 = 自动探测；非空时严格使用该文件，找不到或不可执行会直接报错，不回退。底部「保存」也会写入此路径；重启 llama-server 后生效。扫描只查安装目录 bin/ 与当前可执行文件所在目录，不执行候选文件。" data-i18n-title="留空 = 自动探测；非空时严格使用该文件，找不到或不可执行会直接报错，不回退。底部「保存」也会写入此路径；重启 llama-server 后生效。扫描只查安装目录 bin/ 与当前可执行文件所在目录，不执行候选文件。">?</span></div>
            <div class="rowline">
              <input id="sLlamaExe" placeholder="留空 = 自动探测" data-i18n-placeholder="留空 = 自动探测">
              <button id="sPickLlama" type="button" data-i18n="浏览…">浏览…</button>
              <button id="sScanLlama" type="button" data-i18n="扫描">扫描</button>
            </div>
            <div class="rowline" id="sLlamaScanRow" hidden>
              <select id="sLlamaScan"></select>
              <button id="sUseLlamaScan" type="button" data-i18n="使用所选">使用所选</button>
            </div>
            <div class="rowline">
              <button id="sSaveLlama" type="button" data-i18n="保存路径">保存路径</button>
              <button id="sSaveRestartLlama" type="button" data-i18n="保存并重启">保存并重启</button>
            </div>
            <div class="hintx" id="sLlamaHint">—</div>
          </div>
          <div class="fld"><div class="help-label"><label data-i18n="总工作区">总工作区</label><span class="help-dot" ${HD} title="所有工作区都在这个目录下；修改时可选择是否迁移旧工作区。旧路径工作区也可以随时用右边按钮迁入当前总工作区。" data-i18n-title="所有工作区都在这个目录下；修改时可选择是否迁移旧工作区。旧路径工作区也可以随时用右边按钮迁入当前总工作区。">?</span></div>
            <div class="rowline"><input id="sRootFolder"><button data-act="pickRoot" type="button" data-i18n="浏览…">浏览…</button><button id="sMigrateLegacy" type="button" disabled data-i18n="迁入旧路径">迁入旧路径</button></div>
          </div>
          <div class="fld" id="sConsoleRow" hidden>
            <div class="help-label"><label data-i18n="控制台">控制台</label><span class="help-dot" ${HD} title="浏览器模式没有外壳工具栏：模型、参数、服务状态都在控制台里。" data-i18n-title="浏览器模式没有外壳工具栏：模型、参数、服务状态都在控制台里。">?</span></div>
            <div class="rowline"><button id="sOpenConsole" type="button" data-i18n="打开控制台">打开控制台</button></div>
          </div>
          <div class="set-sub" id="componentsDownload">
            <div class="help-label"><h4 class="set-sub-title" data-i18n="组件与下载">组件与下载</h4><span class="help-dot" ${HD} title="下载与安装需要一些时间；安装只写组件目录，不启动 llama-server。" data-i18n-title="下载与安装需要一些时间；安装只写组件目录，不启动 llama-server。">?</span></div>
            <div id="componentsHint" class="hintx">—</div>
            <div id="componentsList" class="comp-list"></div>
            <div class="rowline">
              <input id="componentsMirrorOrder" title="mirrors">
              <button id="componentsMirrorSave" data-i18n="保存">保存</button>
              <button id="componentsReload" type="button" data-i18n="刷新组件">刷新组件</button>
            </div>
            <div id="componentsError" class="hintx" hidden></div>
            <div class="set-sub" id="tlhUpdate">
              <h4 class="set-sub-title" id="tlhUpdateTitle"></h4>
              <div class="hintx" id="tlhUpdateHint"></div>
              <div class="hintx" id="tlhUpdateVersion">—</div>
              <div class="hintx" id="tlhUpdateStatus">—</div>
              <div class="hintx" id="tlhUpdateLinks"></div>
              <div class="rowline">
                <button id="tlhUpdateCheck" type="button"></button>
                <button id="tlhUpdateStage" type="button"></button>
                <button id="tlhUpdateApply" type="button"></button>
                <button id="tlhUpdateRefresh" type="button"></button>
              </div>
              <div class="hintx" id="tlhUpdateApplyHint"></div>
              <div class="hintx" id="tlhUpdateRollbackHint"></div>
              <div class="hintx" id="tlhUpdateResult" style="white-space:pre-wrap"></div>
              <div class="hintx" id="tlhUpdateError" hidden></div>
            </div>
          </div>
        </section>

        <section class="set-mod" id="setDisplay">
          <h3 class="set-mod-title" data-i18n="显示设置">显示设置</h3>
          <div class="fld"><div class="help-label"><label data-i18n="语言">语言</label><span class="help-dot" ${HD} title="界面语言。技术日志、模型输出和部分动态技术文案仍保留原文。" data-i18n-title="界面语言。技术日志、模型输出和部分动态技术文案仍保留原文。">?</span></div>
            <select id="sLang">
              <option value="zh" data-i18n="简体中文">简体中文</option>
              <option value="en" data-i18n="English">English</option>
            </select>
          </div>
          <label class="dlg-tip set-switch">
            <input type="checkbox" id="sShowSpaces"> <span data-i18n="代码块里用「·」显示行首缩进">代码块里用「·」显示行首缩进</span>
          </label>
          <div class="set-switch-line">
            <label class="dlg-tip set-switch">
              <input type="checkbox" id="sTextOutline"> <span data-i18n="背景图文字加淡轮廓">背景图文字加淡轮廓</span>
            </label>
            <span class="help-dot" ${HD} title="关闭后仍按背景明暗自动切换黑/白字" data-i18n-title="关闭后仍按背景明暗自动切换黑/白字">?</span>
          </div>
          <div class="set-switch-line">
            <label class="dlg-tip set-switch">
              <input type="checkbox" id="sStream"> <span data-i18n="流式传输">流式传输</span>
            </label>
            <span class="help-dot" ${HD} title="默认开启；关闭后回答完成再一次性显示" data-i18n-title="默认开启；关闭后回答完成再一次性显示">?</span>
          </div>
          <div class="fld" style="margin-top:14px"><label data-i18n="回答结束后滚动到">回答结束后滚动到</label>
            <select id="sScrollReply">
              <option value="bottom" data-i18n="回答的最底部">回答的最底部</option>
              <option value="top" data-i18n="回答的开头">回答的开头</option>
            </select>
          </div>
        </section>

        <section class="set-mod" id="setHarness">
          <h3 class="set-mod-title" data-i18n="harness设置">harness设置</h3>
          <div class="fld"><label data-i18n="系统提示词">系统提示词</label><textarea id="sSystem" rows="3" style="width:100%"></textarea></div>
          <details class="sys-adv" id="sSysAdv">
            <summary><b data-i18n="buildSystem（高级）">buildSystem（高级）</b></summary>
            <div class="hintx" data-i18n="警告：开启接管后，工作区说明、工具等内置提示都会被替换；文件工具可能找不到路径或行为异常。">警告：开启接管后，工作区说明、工具等内置提示都会被替换；文件工具可能找不到路径或行为异常。</div>
            <div class="set-switch-line">
              <label class="dlg-tip" style="display:flex;align-items:center;gap:7px;margin:6px 0">
                <input type="checkbox" id="sSysOverride"> <span data-i18n="完全接管 buildSystem">完全接管 buildSystem</span>
              </label>
              <span class="help-dot" ${HD} title="未勾选时这里显示的是当前 buildSystem 预览，修改不会生效；勾选「完全接管」后以它为基础改写。" data-i18n-title="未勾选时这里显示的是当前 buildSystem 预览，修改不会生效；勾选「完全接管」后以它为基础改写。">?</span>
            </div>
            <div class="fld"><textarea id="sSysOverrideText" rows="6" style="width:100%" data-i18n-placeholder="在这里写完整的系统提示词…" placeholder="在这里写完整的系统提示词…"></textarea></div>
            <div class="rowline"><button type="button" id="sSysFill" data-i18n="填入当前 buildSystem 输出">填入当前 buildSystem 输出</button></div>
          </details>
          <div class="fld"><label data-i18n="新会话默认工具权限">新会话默认工具权限</label>
            <select id="sToolLevel">
              <option value="off" data-i18n="权限关闭">关闭</option>
              <option value="read" data-i18n="只读（列目录 / 读文件 / 搜索）">只读（列目录 / 读文件 / 搜索）</option>
              <option value="write" data-i18n="工作区可写（+ 写文件 / 改文件 / 删除）">工作区可写（+ 写文件 / 改文件 / 删除）</option>
              <option value="full" data-i18n="完全访问（+ 执行命令）">完全访问（+ 执行命令）</option>
            </select>
          </div>
          <div class="hintx" id="toolHint">—</div>
          <div class="hintx" id="modelPromptHint">—</div>
          <div class="hintx" id="sumHint">—</div>
        </section>
      </div>
    </div>
    <div class="dlg-f">
      <button id="sReset" data-i18n="恢复默认">恢复默认</button><button class="primary" id="sSave" data-i18n="保存">保存</button>
    </div>
  </div>`;

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.SETTINGS_MARKUP = SETTINGS_MARKUP;
})();
