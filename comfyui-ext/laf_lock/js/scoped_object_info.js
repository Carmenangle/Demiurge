(() => {
  const params = new URLSearchParams(location.search);
  if (params.get("laf_lock") !== "1" || params.get("laf_full") === "1" || window.__lafScopedObjectInfo) return;
  const types = [...new Set(params.getAll("laf_type").map((type) => type.trim()).filter(Boolean))];
  if (!types.length) return;

  const nativeFetch = window.fetch.bind(window);
  window.__lafScopedObjectInfo = true;
  window.fetch = (input, init) => {
    let request;
    try {
      request = new Request(input, init);
    } catch {
      return nativeFetch(input, init);
    }
    const url = new URL(request.url);
    if (request.method !== "GET" || url.origin !== location.origin || url.pathname.replace(/\/$/, "") !== "/api/object_info") {
      return nativeFetch(input, init);
    }

    return (async () => {
      const entries = [];
      let next = 0;
      const workers = Array.from({ length: Math.min(8, types.length) }, async () => {
        while (next < types.length) {
          const type = types[next++];
          const typedUrl = new URL(url.href);
          typedUrl.pathname = `${url.pathname.replace(/\/$/, "")}/${encodeURIComponent(type)}`;
          const response = await nativeFetch(new Request(typedUrl, request));
          if (!response.ok) throw new Error(`object_info ${response.status}`);
          const payload = await response.json();
          if (payload[type]) entries.push([type, payload[type]]);
        }
      });
      try {
        await Promise.all(workers);
        return new Response(JSON.stringify(Object.fromEntries(entries)), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      } catch (error) {
        return new Response(JSON.stringify({ error: error instanceof Error ? error.message : String(error) }), {
          status: 502,
          headers: { "Content-Type": "application/json" },
        });
      }
    })();
  };
})();
