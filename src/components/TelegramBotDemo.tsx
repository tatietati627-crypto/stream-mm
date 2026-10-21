import React, { useState } from 'react';
import { Send, Video, Copy, Check, ExternalLink, Play, Film, CheckCheck } from 'lucide-react';

interface SampleVideo {
  id: number;
  filename: string;
  sizeMB: number;
  videoUrl: string;
}

const sampleVideos: SampleVideo[] = [
  {
    id: 1042,
    filename: 'Inception_1080p_60fps.mp4',
    sizeMB: 1850,
    videoUrl: 'https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4',
  },
  {
    id: 1043,
    filename: 'Cyberpunk_City_4K.mp4',
    sizeMB: 2420,
    videoUrl: 'https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ElephantsDream.mp4',
  },
  {
    id: 1044,
    filename: 'Nature_Documentary_HDR.mkv',
    sizeMB: 980,
    videoUrl: 'https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4',
  },
];

export const TelegramBotDemo: React.FC = () => {
  const [messages, setMessages] = useState<Array<{ sender: 'user' | 'bot'; text: string; streamUrl?: string; fileName?: string; sizeMB?: number; time: string }>>([
    {
      sender: 'bot',
      text: '🎬 **Telegram Video Streamer Bot**\n\nОтправьте мне любое видео или файл до 2–4 ГБ.\nЯ моментально сгенерирую прямую ссылку на поток для HTML5-плееров.',
      time: '23:15',
    },
  ]);

  const [selectedVideo, setSelectedVideo] = useState<SampleVideo>(sampleVideos[0]);
  const [isProcessing, setIsProcessing] = useState(false);
  const [activeStreamUrl, setActiveStreamUrl] = useState<string | null>(null);
  const [copiedUrl, setCopiedUrl] = useState<string | null>(null);

  const fqdn = 'https://my-streamer.up.railway.app';

  const handleSendVideo = () => {
    if (isProcessing) return;

    const currentTime = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

    // 1. User sends video message
    const userMsg = {
      sender: 'user' as const,
      text: `📹 Sent video: ${selectedVideo.filename} (${(selectedVideo.sizeMB / 1024).toFixed(2)} GB)`,
      time: currentTime,
    };

    setMessages((prev) => [...prev, userMsg]);
    setIsProcessing(true);

    // 2. Bot responds with processing status
    setTimeout(() => {
      const processingMsg = {
        sender: 'bot' as const,
        text: '⏳ *Загрузка и пересылка видео в хранилище BIN_CHANNEL...*',
        time: currentTime,
      };
      setMessages((prev) => [...prev, processingMsg]);

      // 3. Bot completes forwarding and returns stream URL
      setTimeout(() => {
        const streamUrl = `${fqdn}/stream/${selectedVideo.id}/${encodeURIComponent(selectedVideo.filename)}`;
        const sizeGB = (selectedVideo.sizeMB / 1024).toFixed(2);

        const botReply = {
          sender: 'bot' as const,
          text: `✅ **Прямая ссылка на видеопоток готова!**\n\n📁 **Файл:** \`${selectedVideo.filename}\`\n📦 **Размер:** \`${sizeGB} GB\`\n🔗 **Ссылка:** \`${streamUrl}\`\n\n💡 *Поддержка HTTP Range Requests (перемотка и буферизация включены).*`,
          streamUrl,
          fileName: selectedVideo.filename,
          sizeMB: selectedVideo.sizeMB,
          time: currentTime,
        };

        // Replace processing message with complete message
        setMessages((prev) => [...prev.slice(0, -1), botReply]);
        setIsProcessing(false);
        setActiveStreamUrl(selectedVideo.videoUrl);
      }, 1200);
    }, 600);
  };

  const handleCopy = (url: string) => {
    navigator.clipboard.writeText(url);
    setCopiedUrl(url);
    setTimeout(() => setCopiedUrl(null), 2000);
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      {/* Telegram Chat Simulation */}
      <div className="lg:col-span-7 bg-slate-900 border border-slate-800 rounded-xl overflow-hidden shadow-xl flex flex-col h-[580px]">
        {/* Telegram Top Bar */}
        <div className="p-3 bg-slate-950 border-b border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-full bg-gradient-to-tr from-sky-500 to-indigo-500 flex items-center justify-center text-white font-bold text-xs">
              🤖
            </div>
            <div>
              <div className="text-xs font-bold text-white">VideoStreamerBot</div>
              <div className="text-[10px] text-emerald-400">bot · online</div>
            </div>
          </div>

          <div className="text-xs font-mono text-slate-500">
            BIN_CHANNEL: -100192837482
          </div>
        </div>

        {/* Messages Body */}
        <div className="flex-1 p-4 overflow-y-auto space-y-3 bg-slate-950/60 font-sans text-xs">
          {messages.map((msg, idx) => (
            <div
              key={idx}
              className={`flex flex-col ${msg.sender === 'user' ? 'items-end' : 'items-start'}`}
            >
              <div
                className={`max-w-[85%] p-3 rounded-2xl whitespace-pre-wrap ${
                  msg.sender === 'user'
                    ? 'bg-sky-600 text-white rounded-br-none'
                    : 'bg-slate-800 text-slate-200 border border-slate-700/60 rounded-bl-none'
                }`}
              >
                <div>{msg.text}</div>

                {msg.streamUrl && (
                  <div className="mt-3 pt-3 border-t border-slate-700 flex flex-wrap items-center gap-2">
                    <button
                      onClick={() => handleCopy(msg.streamUrl!)}
                      className="flex items-center gap-1.5 px-3 py-1.5 bg-sky-500 hover:bg-sky-400 text-slate-950 font-bold rounded-lg text-[11px] transition-colors"
                    >
                      {copiedUrl === msg.streamUrl ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                      <span>{copiedUrl === msg.streamUrl ? 'Скопировано!' : 'Копировать ссылку'}</span>
                    </button>

                    <button
                      onClick={() => setActiveStreamUrl(selectedVideo.videoUrl)}
                      className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-700 hover:bg-slate-600 text-slate-200 font-medium rounded-lg text-[11px] transition-colors"
                    >
                      <Play className="w-3.5 h-3.5 fill-current" />
                      <span>Открыть плеер</span>
                    </button>
                  </div>
                )}
              </div>
              <span className="text-[10px] text-slate-500 mt-1 px-1">{msg.time}</span>
            </div>
          ))}
        </div>

        {/* Video Upload Selection Toolbar */}
        <div className="p-3 bg-slate-900 border-t border-slate-800 space-y-2">
          <div className="text-[11px] font-mono text-slate-400">Выберите пример файла для симуляции:</div>
          <div className="flex flex-wrap items-center gap-2">
            {sampleVideos.map((video) => (
              <button
                key={video.id}
                onClick={() => setSelectedVideo(video)}
                className={`px-3 py-1.5 rounded-lg text-xs font-mono transition-all flex items-center gap-1.5 ${
                  selectedVideo.id === video.id
                    ? 'bg-sky-500/20 text-sky-300 border border-sky-500/40'
                    : 'bg-slate-800 text-slate-400 hover:text-slate-200 border border-slate-700'
                }`}
              >
                <Film className="w-3 h-3" />
                <span>{video.filename} ({(video.sizeMB / 1024).toFixed(1)} GB)</span>
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2 pt-2">
            <button
              onClick={handleSendVideo}
              disabled={isProcessing}
              className="w-full flex items-center justify-center gap-2 py-2.5 bg-sky-500 hover:bg-sky-400 disabled:opacity-50 text-slate-950 font-bold rounded-lg text-xs transition-colors"
            >
              <Send className="w-4 h-4" />
              <span>{isProcessing ? 'Бот обрабатывает файл...' : 'Отправить видео боту'}</span>
            </button>
          </div>
        </div>
      </div>

      {/* Embedded HTML5 Player Tester */}
      <div className="lg:col-span-5 bg-slate-900 border border-slate-800 rounded-xl p-4 shadow-xl flex flex-col">
        <div className="pb-3 border-b border-slate-800 flex items-center justify-between">
          <h3 className="text-xs font-mono font-bold text-slate-200 flex items-center gap-2">
            <Video className="w-4 h-4 text-emerald-400" />
            <span>Плеер для проверки перемотки (HTML5)</span>
          </h3>
          <span className="text-[10px] font-mono text-emerald-400 bg-emerald-500/10 px-2 py-0.5 rounded border border-emerald-500/20">
            HTTP 206 Enabled
          </span>
        </div>

        <div className="flex-1 flex flex-col justify-center my-4 bg-slate-950 rounded-lg overflow-hidden border border-slate-800 aspect-video relative">
          {activeStreamUrl ? (
            <video
              src={activeStreamUrl}
              controls
              autoPlay
              className="w-full h-full object-contain"
            />
          ) : (
            <div className="text-center p-6 space-y-2 text-slate-500">
              <Film className="w-8 h-8 mx-auto stroke-1" />
              <div className="text-xs font-mono">Отправьте видео боту, чтобы запустить поток здесь</div>
            </div>
          )}
        </div>

        <div className="p-3 bg-slate-950 rounded-lg border border-slate-800 space-y-1.5 text-[11px] font-mono text-slate-400">
          <div className="flex justify-between">
            <span>Статус соединения:</span>
            <span className="text-emerald-400">206 Partial Content</span>
          </div>
          <div className="flex justify-between">
            <span>Перемотка (Scrubbing):</span>
            <span className="text-emerald-400">Работает (Range bytes)</span>
          </div>
          <div className="flex justify-between">
            <span>Формат ссылок:</span>
            <span className="text-sky-400">{fqdn}/stream/{selectedVideo.id}/...</span>
          </div>
        </div>
      </div>
    </div>
  );
};
