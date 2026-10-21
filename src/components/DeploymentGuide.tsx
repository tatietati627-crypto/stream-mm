import React from 'react';
import { ExternalLink, CheckCircle2, Shield, Radio, Terminal, Server, ArrowRight } from 'lucide-react';

export const DeploymentGuide: React.FC = () => {
  return (
    <div className="space-y-6">
      <div className="bg-slate-900 border border-slate-800 rounded-xl p-6 shadow-xl space-y-8">
        <div>
          <h3 className="text-xl font-bold text-white flex items-center gap-2">
            <Server className="w-6 h-6 text-sky-400" />
            <span>Инструкция по развертыванию на Railway за 2 минуты</span>
          </h3>
          <p className="text-xs text-slate-400 mt-1">
            Пошаговое руководство по созданию Telegram бота, канала-хранилища и деплоя проекта на Railway.
          </p>
        </div>

        {/* Step 1 */}
        <div className="flex gap-4 p-4 bg-slate-950 rounded-xl border border-slate-800">
          <div className="w-8 h-8 rounded-full bg-sky-500/10 border border-sky-500/30 flex items-center justify-center text-sky-400 font-bold text-xs shrink-0 font-mono">
            01
          </div>
          <div className="space-y-2 text-xs">
            <h4 className="text-sm font-bold text-slate-200">Получение API_ID и API_HASH</h4>
            <p className="text-slate-400 leading-relaxed">
              Перейдите на официальный портал Telegram <a href="https://my.telegram.org" target="_blank" rel="noreferrer" className="text-sky-400 underline inline-flex items-center gap-0.5">my.telegram.org <ExternalLink className="w-3 h-3" /></a>, авторизуйтесь по номеру телефона, создайте новое приложение в разделе "API development tools" и скопируйте <code className="text-emerald-400 bg-slate-900 px-1 py-0.5 rounded">API_ID</code> и <code className="text-emerald-400 bg-slate-900 px-1 py-0.5 rounded">API_HASH</code>.
            </p>
          </div>
        </div>

        {/* Step 2 */}
        <div className="flex gap-4 p-4 bg-slate-950 rounded-xl border border-slate-800">
          <div className="w-8 h-8 rounded-full bg-sky-500/10 border border-sky-500/30 flex items-center justify-center text-sky-400 font-bold text-xs shrink-0 font-mono">
            02
          </div>
          <div className="space-y-2 text-xs">
            <h4 className="text-sm font-bold text-slate-200">Создание Бота через @BotFather</h4>
            <p className="text-slate-400 leading-relaxed">
              Откройте Telegram и найдите бота <code className="text-sky-300 bg-slate-900 px-1.5 py-0.5 rounded">@BotFather</code>. Отправьте команду <code className="text-emerald-400 bg-slate-900 px-1 py-0.5 rounded">/newbot</code>, задайте имя и юзернейм для вашего видео-стримера. Скопируйте полученный <code className="text-emerald-400 bg-slate-900 px-1 py-0.5 rounded">BOT_TOKEN</code>.
            </p>
          </div>
        </div>

        {/* Step 3 */}
        <div className="flex gap-4 p-4 bg-slate-950 rounded-xl border border-slate-800">
          <div className="w-8 h-8 rounded-full bg-sky-500/10 border border-sky-500/30 flex items-center justify-center text-sky-400 font-bold text-xs shrink-0 font-mono">
            03
          </div>
          <div className="space-y-2 text-xs">
            <h4 className="text-sm font-bold text-slate-200">Создание канала-хранилища (BIN_CHANNEL)</h4>
            <p className="text-slate-400 leading-relaxed">
              Создайте новый **приватный Telegram-канал**. Добавьте вашего только что созданного бота в этот канал и назначьте его **Администратором** (с правами на отправку сообщений). Узнать ID канала со знаком минус (например <code className="text-emerald-400 bg-slate-900 px-1 py-0.5 rounded">-100192837482</code>) можно через бота <code className="text-sky-300 bg-slate-900 px-1 py-0.5 rounded">@raw_data_bot</code> или переслав сообщение из канала.
            </p>
          </div>
        </div>

        {/* Step 4 */}
        <div className="flex gap-4 p-4 bg-slate-950 rounded-xl border border-slate-800">
          <div className="w-8 h-8 rounded-full bg-sky-500/10 border border-sky-500/30 flex items-center justify-center text-sky-400 font-bold text-xs shrink-0 font-mono">
            04
          </div>
          <div className="space-y-2 text-xs">
            <h4 className="text-sm font-bold text-slate-200">Деплой на Railway</h4>
            <ol className="list-disc list-inside space-y-1 text-slate-400">
              <li>Загрузите исходные файлы проекта (<code className="text-slate-200 font-mono">main.py</code>, <code className="text-slate-200 font-mono">requirements.txt</code>, <code className="text-slate-200 font-mono">Procfile</code>) в ваш GitHub репозиторий.</li>
              <li>Перейдите на <a href="https://railway.app" target="_blank" rel="noreferrer" className="text-sky-400 underline">Railway.app</a> и нажмите **New Project** -&gt; **Deploy from GitHub repo**.</li>
              <li>В разделе **Variables** вставьте все переменные окружения (<code className="text-slate-200 font-mono">API_ID</code>, <code className="text-slate-200 font-mono">API_HASH</code>, <code className="text-slate-200 font-mono">BOT_TOKEN</code>, <code className="text-slate-200 font-mono">BIN_CHANNEL</code>, <code className="text-slate-200 font-mono">FQDN</code>).</li>
              <li>В разделе **Settings** скопируйте автоматически сгенерированный **Public Networking Domain** и укажите его в переменной <code className="text-slate-200 font-mono">FQDN</code>.</li>
            </ol>
          </div>
        </div>

        {/* Verification callout */}
        <div className="p-4 bg-emerald-950/30 border border-emerald-500/30 rounded-xl flex items-start gap-3">
          <CheckCircle2 className="w-5 h-5 text-emerald-400 shrink-0 mt-0.5" />
          <div className="text-xs space-y-1 text-emerald-200">
            <div className="font-bold">Сервис запущен!</div>
            <p className="text-emerald-300/80 leading-relaxed">
              Теперь вы можете написать боту <code className="font-mono text-emerald-200">/start</code>, отправить любой видеофайл до 2–4 ГБ и мгновенно получить прямую ссылку на видеопоток с поддержкой быстрой перемотки в плеере!
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};
