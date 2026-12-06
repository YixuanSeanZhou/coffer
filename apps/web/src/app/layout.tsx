import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";
import { AuthProvider } from "@/components/AuthProvider";
import { CurrencyProvider } from "@/components/CurrencyProvider";
import { CompanionProvider } from "@/components/assistant/CompanionContext";
import "./globals.css";

const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
  display: "swap",
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Coffer — Self-Hosted Cash Flow & Wealth Intelligence",
  description:
    "Executive personal finance ledger with automated Plaid syncing, interactive Sankey cash flow visualization, and historical net worth tracking.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${inter.variable} ${jetbrainsMono.variable} dark`}
    >
      <body className="min-h-screen bg-slate-950 font-sans text-slate-100">
        <AuthProvider>
          <CurrencyProvider>
            <CompanionProvider>{children}</CompanionProvider>
          </CurrencyProvider>
        </AuthProvider>
      </body>
    </html>
  );
}
