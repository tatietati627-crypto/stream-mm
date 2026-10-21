import React, { useState } from 'react';
import { Play, Radio, Cpu, RefreshCw, Layers, CheckCircle2, AlertCircle } from 'lucide-react';

export const StreamSimulator: React.FC = () => {
  const fileSize = 2147483648; // 2 GB file
  const [startByte, setStartByte] = useState<number>(0);
  const [rangeLength, setRangeLength] = useState<number>(10485760); // 10 MB chunk
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamProgress, setStreamProgress] = useState(0);

  const endByte = Math.min(startByte + rangeLength - 1, fileSize - 1);
  const contentLength = endByte - startByte + 1;

  const handleStartStream = () => {
    setIsStreaming(true);
    setStreamProgress(0);

    const interval = setInterval(() => {
      setStreamProgress((prev) => {
        if (prev >= 100) {
          clearInterval(interval);
          setIsStreaming(false);
          return 100;
        }
        return prev + 10;
      });
    }, 150);
  };

  const handleSeek = (percentage: number) => {
    const newStart = Math.floor((percentage / 100) * fileSize);
    setStartByte(newStart);
    setStreamProgress(0);
  };

  const formatMB = (bytes: number) => (bytes / (1024 * 1024)).toFixed(2);

  return (
    <div className="space-y-6">
      <div className="bg-slate-900 border border-slate-800 rounded-xl p-6 shadow-xl">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-6 border-b border-slate-800">
          <div>
            <h3 className="text-lg font-bold text-white flex items-center gap-2">
              <Radio className="w-5 h-5 text-emerald-400" />
              <span>Симуляция HTTP Range Requests & Chunk Streaming</span>
            </h3>
            <p className="text-xs text-slate-400 mt-1">
              Проверьте, как HTML5-плееры запрашивают произвольные чанки 2GB видео из Telegram через aiohttp.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={() => handleSeek(0)}
              className="px-3 py-1.5 text-xs font-mono bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 transition-colors"
            >
              Начало (0%)
            </button>
            <button
              onClick={() => handleSeek(50)}
              className="px-3 py-1.5 text-xs font-mono bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 transition-colors"
            >
              Перемотка (50%)
            </button>
            <button
              onClick={() => handleSeek(90)}
              className="px-3 py-1.5 text-xs font-mono bg-slate-800 text-slate-300 hover:text-white rounded-lg border border-slate-700 transition-colors"
            >
              Конец (90%)
            </button>
          </div>
        </div>

        {/* Range Controls */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6 my-6">
          <div className="space-y-3">
            <label className="text-xs font-mono text-slate-300 flex justify-between">
              <span>Смещение начала (Start Byte):</span>
              <span className="text-emerald-400">{startByte.toLocaleString()} bytes ({formatMB(startByte)} MB)</span>
            </label>
            <input
              type="range"
              min={0}
              max={fileSize - 10485760}
              step={1048576}
              value={startByte}
              onChange={(e) => setStartByte(Number(e.target.value))}
              className="w-full accent-emerald-500 bg-slate-800 h-2 rounded-lg cursor-pointer"
            />
          </div>

          <div className="space-y-3">
            <label className="text-xs font-mono text-slate-300 flex justify-between">
              <span>Размер чанка (Chunk Range Size):</span>
              <span className="text-emerald-400">{formatMB(rangeLength)} MB</span>
            </label>
            <select
              value={rangeLength}
              onChange={(e) => setRangeLength(Number(e.target.value))}
              className="w-full bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 text-xs font-mono text-slate-200 focus:outline-none focus:border-emerald-500"
            >
              <option value={524288}>512 KB (стандартный чанк MTProto)</option>
              <option value={5242880}>5 MB</option>
              <option value={10485760}>10 MB (стандартный буфер плеера)</option>
              <option value={52428800}>50 MB</option>
            </select>
          </div>
        </div>

        {/* Visual Progress Track */}
        <div className="p-4 bg-slate-950 rounded-xl border border-slate-800 space-y-3">
          <div className="flex justify-between text-xs font-mono text-slate-400">
            <span>Файл в Telegram: 2.00 GB (2,147,483,648 bytes)</span>
            <span>Запрошено: {formatMB(contentLength)} MB</span>
          </div>

          <div className="relative w-full h-6 bg-slate-900 rounded-md overflow-hidden border border-slate-800 flex items-center">
            {/* Range highlight */}
            <div
              className="absolute h-full bg-emerald-500/30 border-l border-r border-emerald-400"
              style={{
                left: `${(startByte / fileSize) * 100}%`,
                width: `${Math.max((contentLength / fileSize) * 100, 1)}%`,
              }}
            />
            {/* Active streaming chunk animation */}
            {isStreaming && (
              <div
                className="absolute h-full bg-emerald-400/80 transition-all duration-150"
                style={{
                  left: `${(startByte / fileSize) * 100}%`,
                  width: `${((contentLength / fileSize) * 100) * (streamProgress / 100)}%`,
                }}
              />
            )}
          </div>

          <div className="flex items-center justify-between text-xs font-mono text-slate-500">
            <span>0 B</span>
            <span>1 GB</span>
            <span>2 GB</span>
          </div>
        </div>

        {/* Request / Response Header Inspection */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-6">
          <div className="bg-slate-950 p-4 rounded-xl border border-slate-800">
            <h4 className="text-xs font-mono text-slate-400 font-semibold mb-2 flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-sky-400" />
              <span>HTTP Входящий заголовок (Плеер -&gt; aiohttp)</span>
            </h4>
            <div className="text-xs font-mono space-y-1 text-slate-300">
              <p><span className="text-sky-400">GET</span> /stream/1042/video.mp4 HTTP/1.1</p>
              <p><span className="text-slate-500">Host:</span> xxx.up.railway.app</p>
              <p className="text-amber-300 font-bold bg-amber-500/10 px-2 py-1 rounded border border-amber-500/20">
                Range: bytes={startByte}-{endByte}
              </p>
              <p><span className="text-slate-500">User-Agent:</span> Mozilla/5.0 HTML5 Video Player</p>
            </div>
          </div>

          <div className="bg-slate-950 p-4 rounded-xl border border-slate-800">
            <h4 className="text-xs font-mono text-slate-400 font-semibold mb-2 flex items-center gap-1.5">
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />
              <span>HTTP Исходящий заголовок (aiohttp -&gt; Плеер)</span>
            </h4>
            <div className="text-xs font-mono space-y-1 text-slate-300">
              <p className="text-emerald-400 font-bold">HTTP/1.1 206 Partial Content</p>
              <p><span className="text-slate-500">Content-Type:</span> video/mp4</p>
              <p><span className="text-slate-500">Content-Length:</span> {contentLength.toLocaleString()}</p>
              <p className="text-emerald-300 font-bold bg-emerald-500/10 px-2 py-1 rounded border border-emerald-500/20">
                Content-Range: bytes {startByte}-{endByte}/{fileSize}
              </p>
              <p><span className="text-slate-500">Accept-Ranges:</span> bytes</p>
              <p><span className="text-slate-500">Access-Control-Allow-Origin:</span> *</p>
            </div>
          </div>
        </div>

        <div className="mt-6 flex justify-end">
          <button
            onClick={handleStartStream}
            disabled={isStreaming}
            className="flex items-center gap-2 px-5 py-2.5 bg-emerald-500 hover:bg-emerald-400 disabled:opacity-50 text-slate-950 font-bold rounded-lg text-xs font-mono transition-all shadow-lg shadow-emerald-500/10"
          >
            {isStreaming ? (
              <>
                <RefreshCw className="w-4 h-4 animate-spin" />
                <span>Стриминг чанков... ({streamProgress}%)</span>
              </>
            ) : (
              <>
                <Play className="w-4 h-4 fill-current" />
                <span>Симулировать запрос чанка</span>
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  );
};
