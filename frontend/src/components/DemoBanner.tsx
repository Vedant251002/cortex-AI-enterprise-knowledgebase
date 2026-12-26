import { useQuery } from "@tanstack/react-query";
import { API_BASE_URL } from "@/api/client";

/** Shows a thin notice when the backend runs without Azure (DEMO_MODE). */
export function DemoBanner(): JSX.Element | null {
  const { data } = useQuery<{ demo?: boolean }>({
    queryKey: ["health"],
    queryFn: async () => {
      const res = await fetch(`${API_BASE_URL}/health`);
      return res.ok ? res.json() : {};
    },
    staleTime: Infinity,
  });
  if (!data?.demo) return null;
  return (
    <div className="no-print border-b border-amber-200 bg-amber-50 px-4 py-2 text-center text-xs text-amber-800">
      Demo mode: running without Azure. Answers are quoted straight from the sample documents instead of being written by
      the AI model.
    </div>
  );
}
