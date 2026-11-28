import { QueryClientProvider } from "@tanstack/react-query";
import { Suspense, lazy, useEffect } from "react";
import { BrowserRouter, Link, Route, Routes } from "react-router";
import { Shell } from "@/components/shell";
import { Empty, Spinner, TooltipProvider } from "@/components/ui";
import { connectLive, queryClient } from "@/lib/live";
import KalshiDesk from "@/pages/KalshiDesk";
import Overview from "@/pages/Overview";

const KrakenDesk = lazy(() => import("@/pages/KrakenDesk"));
const Lab = lazy(() => import("@/pages/Lab"));
const Calibration = lazy(() => import("@/pages/Calibration"));
const Strategies = lazy(() => import("@/pages/Strategies"));
const News = lazy(() => import("@/pages/News"));
const DecisionLog = lazy(() => import("@/pages/DecisionLog"));
const SettingsPage = lazy(() => import("@/pages/Settings"));

function NotFound() {
  return (
    <Empty title="That page does not exist">
      <Link to="/" className="text-accent hover:underline">
        Back to the Overview
      </Link>
    </Empty>
  );
}

export default function App() {
  useEffect(() => {
    connectLive();
  }, []);
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider delayDuration={150} skipDelayDuration={300}>
        <BrowserRouter>
          <Shell>
            <Suspense fallback={<Spinner />}>
              <Routes>
                <Route path="/" element={<Overview />} />
                <Route path="/kalshi" element={<KalshiDesk />} />
                <Route path="/kraken" element={<KrakenDesk />} />
                <Route path="/lab" element={<Lab />} />
                <Route path="/calibration" element={<Calibration />} />
                <Route path="/strategies" element={<Strategies />} />
                <Route path="/news" element={<News />} />
                <Route path="/log" element={<DecisionLog />} />
                <Route path="/settings" element={<SettingsPage />} />
                <Route path="*" element={<NotFound />} />
              </Routes>
            </Suspense>
          </Shell>
        </BrowserRouter>
      </TooltipProvider>
    </QueryClientProvider>
  );
}
