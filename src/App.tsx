import React from 'react';

export default function App() {
  return (
    <main className="h-screen w-screen overflow-hidden bg-black">
      <iframe
        src="/miniapp.html"
        title="Kino+"
        className="block h-full w-full border-0 bg-black"
        allow="fullscreen; autoplay; picture-in-picture"
      />
    </main>
  );
}
