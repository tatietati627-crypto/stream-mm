import React, { useState } from 'react';
import { CodeExplorer } from './components/CodeExplorer';
import { StreamSimulator } from './components/StreamSimulator';
import { TelegramBotDemo } from './components/TelegramBotDemo';
import { RailwayEnvConfig } from './components/RailwayEnvConfig';
import { DeploymentGuide } from './components/DeploymentGuide';
import { FileCode, Radio, Bot, Settings, BookOpen, Server, ExternalLink, Terminal, Download } from 'lucide-react';

export default function App() {
  const [activeTab, setActiveTab] = useState<'code' | 'simulator' | 'bot' | 'env' | 'guide'>('code');

  const handleDownloadAll = () => {
    // Generate main.py download
    const element = document.createElement("a");
    const file = new Blob([
      `# Main python script generated for Railway\n# See Code Files tab for main.py, requirements.txt, and Procfile`
    ], {type: 'text/plain'});
    element.href = URL.createObjectURL(file);
    element.download = "README_RAILWAY_STREAMER.txt";
    document.body.appendChild(element);
    element.click();
    document.body.removeChild(element);
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 font-sans flex flex-col antialiased">
      {/* Top Bar Contract: 3 zones separated by gap-8 */}
      <header className="flex items-center justify-between gap-8 px-6 py-4 border-b border-slate-800/80 bg-slate-900/50 backdrop-blur sticky top-0 z-50">
        {/* Zone 1: Single text element wordmark */}
        <a href="/" className="text-base font-bold font-mono tracking-tight text-white whitespace-nowrap shrink-0 flex items-center gap-2">
          <div className="w-6 h-6 rounded bg-emerald-500 text-slate-950 flex items-center justify-center font-bold text-xs">
            TG
          </div>
          <span>Telegram Video Streamer Bot</span>
        </a>

        {/* Zone 2: 4-5 concise single-line text navigation links */}
        <nav className="hidden md:flex items-center gap-1 bg-slate-950 p-1 rounded-lg border border-slate-800">
          <button
            onClick={() => setActiveTab('code')}
            className={`flex items-center gap-2 px-3 py-1.5 text-xs font-mono font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              activeTab === 'code' ? 'bg-slate-800 text-emerald-400 shadow-sm' : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <FileCode className="w-3.5 h-3.5" />
            <span>Код main.py & Procfile</span>
          </button>

          <button
            onClick={() => setActiveTab('simulator')}
            className={`flex items-center gap-2 px-3 py-1.5 text-xs font-mono font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              activeTab === 'simulator' ? 'bg-slate-800 text-emerald-400 shadow-sm' : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <Radio className="w-3.5 h-3.5" />
            <span>Range Stream Visualizer</span>
          </button>

          <button
            onClick={() => setActiveTab('bot')}
            className={`flex items-center gap-2 px-3 py-1.5 text-xs font-mono font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              activeTab === 'bot' ? 'bg-slate-800 text-emerald-400 shadow-sm' : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <Bot className="w-3.5 h-3.5" />
            <span>Тест Телеграм Бота</span>
          </button>

          <button
            onClick={() => setActiveTab('env')}
            className={`flex items-center gap-2 px-3 py-1.5 text-xs font-mono font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              activeTab === 'env' ? 'bg-slate-800 text-emerald-400 shadow-sm' : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <Settings className="w-3.5 h-3.5" />
            <span>Конфиг .env</span>
          </button>

          <button
            onClick={() => setActiveTab('guide')}
            className={`flex items-center gap-2 px-3 py-1.5 text-xs font-mono font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              activeTab === 'guide' ? 'bg-slate-800 text-emerald-400 shadow-sm' : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <BookOpen className="w-3.5 h-3.5" />
            <span>Инструкция</span>
          </button>
        </nav>

        {/* Zone 3: 1 primary action button */}
        <div className="flex items-center gap-3 shrink-0">
          <a
            href="https://railway.app"
            target="_blank"
            rel="noreferrer"
            className="flex items-center gap-2 px-4 py-2 text-xs font-mono font-bold text-slate-950 bg-emerald-400 hover:bg-emerald-300 rounded-lg transition-colors whitespace-nowrap shrink-0 shadow-lg shadow-emerald-500/10"
          >
            <Server className="w-3.5 h-3.5" />
            <span>Открыть Railway</span>
          </a>
        </div>
      </header>

      {/* Main Container */}
      <main className="flex-1 max-w-7xl w-full mx-auto p-6 space-y-6">
        {/* Mobile Nav Select */}
        <div className="md:hidden bg-slate-900 p-2 rounded-xl border border-slate-800 flex flex-wrap gap-1">
          <button onClick={() => setActiveTab('code')} className={`px-2.5 py-1.5 text-xs font-mono rounded ${activeTab === 'code' ? 'bg-slate-800 text-emerald-400' : 'text-slate-400'}`}>Код</button>
          <button onClick={() => setActiveTab('simulator')} className={`px-2.5 py-1.5 text-xs font-mono rounded ${activeTab === 'simulator' ? 'bg-slate-800 text-emerald-400' : 'text-slate-400'}`}>Стриминг</button>
          <button onClick={() => setActiveTab('bot')} className={`px-2.5 py-1.5 text-xs font-mono rounded ${activeTab === 'bot' ? 'bg-slate-800 text-emerald-400' : 'text-slate-400'}`}>Бот</button>
          <button onClick={() => setActiveTab('env')} className={`px-2.5 py-1.5 text-xs font-mono rounded ${activeTab === 'env' ? 'bg-slate-800 text-emerald-400' : 'text-slate-400'}`}>.env</button>
          <button onClick={() => setActiveTab('guide')} className={`px-2.5 py-1.5 text-xs font-mono rounded ${activeTab === 'guide' ? 'bg-slate-800 text-emerald-400' : 'text-slate-400'}`}>Гайд</button>
        </div>

        {/* Sub-Header Key Metrics Bar */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 p-4 bg-slate-900/60 border border-slate-800 rounded-xl font-mono text-xs">
          <div>
            <div className="text-slate-500">База данных:</div>
            <div className="text-emerald-400 font-bold mt-0.5">Не требуется (BIN_CHANNEL)</div>
          </div>
          <div>
            <div className="text-slate-500">HTTP Протокол:</div>
            <div className="text-sky-400 font-bold mt-0.5">206 Partial Content (Range)</div>
          </div>
          <div>
            <div className="text-slate-500">Стек:</div>
            <div className="text-slate-200 font-bold mt-0.5">Python 3.10+ · Telethon · aiohttp</div>
          </div>
          <div>
            <div className="text-slate-500">Команда запуска:</div>
            <div className="text-amber-300 font-bold mt-0.5">web: python3 main.py</div>
          </div>
        </div>

        {/* Dynamic Tab Views */}
        {activeTab === 'code' && <CodeExplorer />}
        {activeTab === 'simulator' && <StreamSimulator />}
        {activeTab === 'bot' && <TelegramBotDemo />}
        {activeTab === 'env' && <RailwayEnvConfig />}
        {activeTab === 'guide' && <DeploymentGuide />}
      </main>

      {/* Footer */}
      <footer className="border-t border-slate-800/80 bg-slate-950 py-6 px-6 text-xs text-slate-500 font-mono flex flex-col sm:flex-row items-center justify-between gap-4">
        <div>
          <span>Telegram Video Streamer Bot · Railway Monolithic Service</span>
        </div>
        <div className="flex items-center gap-4">
          <span>Python 3.10+</span>
          <span>·</span>
          <span>Telethon 1.36</span>
          <span>·</span>
          <span>aiohttp 3.9</span>
        </div>
      </footer>
    </div>
  );
}
