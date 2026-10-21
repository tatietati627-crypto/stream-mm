import React, { useState } from 'react';
import { Settings, Copy, Check, ShieldCheck, AlertCircle, RefreshCw } from 'lucide-react';

export const RailwayEnvConfig: React.FC = () => {
  const [apiId, setApiId] = useState('12345678');
  const [apiHash, setApiHash] = useState('0123456789abcdef0123456789abcdef');
  const [botToken, setBotToken] = useState('1234567890:ABCdefGHIjklMNOpqrsTUVwxyz');
  const [binChannel, setBinChannel] = useState('-1001234567890');
  const [fqdn, setFqdn] = useState('https://my-streamer.up.railway.app');
  const [port, setPort] = useState('8080');

  const [copiedEnv, setCopiedEnv] = useState(false);
  const [copiedRaw, setCopiedRaw] = useState(false);

  const envString = `API_ID=${apiId}
API_HASH=${apiHash}
BOT_TOKEN=${botToken}
BIN_CHANNEL=${binChannel}
FQDN=${fqdn.replace(/\/$/, '')}
PORT=${port}`;

  const rawCliString = `API_ID="${apiId}" API_HASH="${apiHash}" BOT_TOKEN="${botToken}" BIN_CHANNEL="${binChannel}" FQDN="${fqdn.replace(/\/$/, '')}" PORT="${port}"`;

  const isValidApiId = /^\d+$/.test(apiId);
  const isValidChannel = /^-100\d+$/.test(binChannel) || /^\d+$/.test(binChannel);
  const isValidFqdn = fqdn.startsWith('http://') || fqdn.startsWith('https://');

  const handleCopyEnv = () => {
    navigator.clipboard.writeText(envString);
    setCopiedEnv(true);
    setTimeout(() => setCopiedEnv(false), 2000);
  };

  const handleCopyRaw = () => {
    navigator.clipboard.writeText(rawCliString);
    setCopiedRaw(true);
    setTimeout(() => setCopiedRaw(false), 2000);
  };

  return (
    <div className="space-y-6">
      <div className="bg-slate-900 border border-slate-800 rounded-xl p-6 shadow-xl space-y-6">
        <div className="pb-4 border-b border-slate-800">
          <h3 className="text-lg font-bold text-white flex items-center gap-2">
            <Settings className="w-5 h-5 text-sky-400" />
            <span>Конфигуратор переменных окружения Railway</span>
          </h3>
          <p className="text-xs text-slate-400 mt-1">
            Заполните ваши данные Telegram для быстрой генерации настроек Railway и файлов `.env`.
          </p>
        </div>

        {/* Inputs */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs font-mono">
          <div className="space-y-1.5">
            <label className="text-slate-300 font-semibold flex justify-between">
              <span>API_ID (integer)</span>
              {!isValidApiId && <span className="text-amber-400 text-[10px]">Должно быть числом</span>}
            </label>
            <input
              type="text"
              value={apiId}
              onChange={(e) => setApiId(e.target.value)}
              placeholder="12345678"
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-slate-200 focus:outline-none focus:border-sky-500"
            />
            <p className="text-[10px] text-slate-500">Получите на https://my.telegram.org</p>
          </div>

          <div className="space-y-1.5">
            <label className="text-slate-300 font-semibold">API_HASH (string)</label>
            <input
              type="text"
              value={apiHash}
              onChange={(e) => setApiHash(e.target.value)}
              placeholder="0123456789abcdef..."
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-slate-200 focus:outline-none focus:border-sky-500"
            />
            <p className="text-[10px] text-slate-500">32-символьная строка из my.telegram.org</p>
          </div>

          <div className="space-y-1.5">
            <label className="text-slate-300 font-semibold">BOT_TOKEN (от @BotFather)</label>
            <input
              type="text"
              value={botToken}
              onChange={(e) => setBotToken(e.target.value)}
              placeholder="1234567890:ABCdef..."
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-slate-200 focus:outline-none focus:border-sky-500"
            />
            <p className="text-[10px] text-slate-500">Токен телеграм бота</p>
          </div>

          <div className="space-y-1.5">
            <label className="text-slate-300 font-semibold flex justify-between">
              <span>BIN_CHANNEL (ID со знаком минус)</span>
              {!isValidChannel && <span className="text-amber-400 text-[10px]">Рекомендуется -100...</span>}
            </label>
            <input
              type="text"
              value={binChannel}
              onChange={(e) => setBinChannel(e.target.value)}
              placeholder="-1001234567890"
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-slate-200 focus:outline-none focus:border-sky-500"
            />
            <p className="text-[10px] text-slate-500">ID приватного или публичного канала-хранилища</p>
          </div>

          <div className="space-y-1.5">
            <label className="text-slate-300 font-semibold flex justify-between">
              <span>FQDN (Railway Public Domain)</span>
              {!isValidFqdn && <span className="text-amber-400 text-[10px]">Начинается с https://</span>}
            </label>
            <input
              type="text"
              value={fqdn}
              onChange={(e) => setFqdn(e.target.value)}
              placeholder="https://xxx.up.railway.app"
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-slate-200 focus:outline-none focus:border-sky-500"
            />
            <p className="text-[10px] text-slate-500">Без слэша в конце</p>
          </div>

          <div className="space-y-1.5">
            <label className="text-slate-300 font-semibold">PORT (по умолчанию 8080)</label>
            <input
              type="text"
              value={port}
              onChange={(e) => setPort(e.target.value)}
              placeholder="8080"
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-slate-200 focus:outline-none focus:border-sky-500"
            />
            <p className="text-[10px] text-slate-500">Railway подставляет свой PORT автоматически</p>
          </div>
        </div>

        {/* Output Block */}
        <div className="space-y-4 pt-4 border-t border-slate-800">
          <div className="flex items-center justify-between">
            <span className="text-xs font-mono font-bold text-slate-300">Сгенерированный блок переменный для Railway:</span>
            <button
              onClick={handleCopyEnv}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-sky-500 hover:bg-sky-400 text-slate-950 font-bold rounded-lg text-xs font-mono transition-colors"
            >
              {copiedEnv ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              <span>{copiedEnv ? 'Скопировано!' : 'Скопировать RAW .env'}</span>
            </button>
          </div>

          <div className="p-4 bg-slate-950 rounded-xl border border-slate-800 font-mono text-xs text-emerald-400 leading-relaxed overflow-x-auto">
            <pre>{envString}</pre>
          </div>
        </div>
      </div>
    </div>
  );
};
