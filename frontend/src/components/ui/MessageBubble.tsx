import React, { useState } from "react";
import { motion } from "framer-motion";
import { Bot, Check, Copy, FileText, ThumbsDown, ThumbsUp, UserRound } from "lucide-react";
import { MarkdownRenderer } from "./MarkdownRenderer";

export type MessageBubbleProps = {
  type: "user" | "assistant";
  content: string;
  author?: string | null;
  timestamp?: Date;
  sources?: any[];
  isError?: boolean;
  onRetry?: () => void;
  onFeedback?: (rating: "up" | "down") => void;
};

export const MessageBubble = ({
  type,
  content,
  author,
  timestamp,
  sources,
  isError,
  onRetry,
  onFeedback,
}: MessageBubbleProps) => {
  const isUser = type === "user";
  const [copied, setCopied] = useState(false);
  const [feedback, setFeedback] = useState<"up" | "down" | null>(null);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content);
    } catch {
      /* clipboard unavailable in insecure contexts — ignore */
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleFeedback = (rating: "up" | "down") => {
    setFeedback(rating);
    onFeedback?.(rating);
  };

  return (
    <motion.div
      role={isError ? "alert" : undefined}
      initial={{ opacity: 0, y: 16, scale: 0.97 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={{ type: "spring", stiffness: 300, damping: 28 }}
      style={{
        display: "flex",
        gap: 10,
        maxWidth: isError ? "100%" : "82%",
        marginLeft: isUser ? "auto" : undefined,
        flexDirection: isUser ? "row-reverse" : "row",
        alignItems: "flex-start",
      }}
    >
      <div
        style={{
          width: 34,
          height: 34,
          borderRadius: 10,
          flexShrink: 0,
          background: isUser
            ? "linear-gradient(135deg, #00D4FF, #7B61FF)"
            : "rgba(255,255,255,0.06)",
          border: isUser ? "none" : "1px solid rgba(255,255,255,0.1)",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 16,
        }}
      >
        {isUser ? <UserRound size={17} color="white" aria-hidden="true" /> : <Bot size={17} color="#CBD5E1" aria-hidden="true" />}
      </div>

      <div
        style={{
          position: "relative",
          padding: "12px 16px",
          borderRadius: isUser ? "18px 6px 18px 18px" : "6px 18px 18px 18px",
          background: isUser
            ? "linear-gradient(135deg, #00D4FF, #7B61FF)"
            : isError
              ? "rgba(255,77,106,0.09)"
              : "rgba(255,255,255,0.05)",
          border: isUser
            ? "none"
            : isError
              ? "1px solid rgba(255,77,106,0.35)"
              : "1px solid rgba(255,255,255,0.08)",
          backdropFilter: isUser ? "none" : "blur(12px)",
          boxShadow: isUser
            ? "0 4px 20px rgba(0,212,255,0.2)"
            : "0 4px 20px rgba(0,0,0,0.3)",
          minWidth: 60,
          flex: isError ? 1 : undefined,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            marginBottom: 6,
            fontSize: 11,
            color: isUser ? "rgba(255,255,255,0.7)" : "#64748B",
          }}
        >
          <span style={{ fontWeight: 600 }}>
            {isUser ? author || "You" : "HealthTech AI"}
          </span>
          {timestamp && !isError && (
            <span>
              {timestamp.toLocaleTimeString([], {
                hour: "2-digit",
                minute: "2-digit",
              })}
            </span>
          )}
        </div>

        <div
          style={{
            fontSize: 14,
            lineHeight: 1.65,
            color: isUser ? "#fff" : isError ? "#FFD3DA" : "#CBD5E1",
            fontFamily: isUser ? "var(--font-body)" : "var(--font-body)",
          }}
        >
          {isUser ? (
            <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
              {content}
            </div>
          ) : (
            <MarkdownRenderer content={content} />
          )}
        </div>

        {sources && sources.length > 0 && (
          <div
            style={{
              marginTop: 10,
              paddingTop: 10,
              borderTop: "1px solid rgba(255,255,255,0.08)",
              display: "flex",
              flexWrap: "wrap",
              gap: 6,
            }}
          >
            <span
              style={{
                fontSize: 11,
                color: "#64748B",
                width: "100%",
                marginBottom: 2,
              }}
            >
              Sources:
            </span>
            {sources.map((src, i) => {
              const label =
                typeof src === "string" ? src : src.filename || src.doc_id || `source ${i + 1}`;
              const score = typeof src === "object" && src !== null ? src.score : undefined;
              const section = typeof src === "object" && src !== null ? src.section : undefined;
              return (
                <motion.button
                  type="button"
                  key={i}
                  initial={{ opacity: 0, scale: 0.9 }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={{ delay: i * 0.05 }}
                  title={`${label}${section ? ` — ${section}` : ""}${typeof score === "number" ? ` (relevance ${score.toFixed(2)})` : ""}`}
                  aria-label={`Source ${label}${typeof score === "number" ? `, relevance ${score.toFixed(2)}` : ""}`}
                  onClick={() => {
                    /* Details are in the tooltip; button keeps citations keyboard-focusable. */
                  }}
                  style={{
                    background: "rgba(0,212,255,0.08)",
                    border: "1px solid rgba(0,212,255,0.25)",
                    borderRadius: 6,
                    padding: "3px 8px",
                    fontSize: 11,
                    color: "#00D4FF",
                    cursor: "pointer",
                    fontFamily: "var(--font-body)",
                  }}
                >
                  <FileText size={12} aria-hidden="true" /> {label}
                  {typeof score === "number" ? ` · ${score.toFixed(2)}` : ""}
                </motion.button>
              );
            })}
          </div>
        )}

        {isError && onRetry && (
          <button
            type="button"
            onClick={onRetry}
            aria-label="Retry request"
            style={{
              marginTop: 10, background: "rgba(0,212,255,0.12)", border: "1px solid rgba(0,212,255,0.35)",
              borderRadius: 6, padding: "5px 12px", fontSize: 12, color: "#7DD3FC", cursor: "pointer",
              fontFamily: "var(--font-body)",
            }}
          >
            ↻ Retry
          </button>
        )}

        {!isUser && onFeedback && !isError && content && (
          <div style={{ display: "flex", gap: 6, marginTop: 10 }} aria-label="Rate this answer">
            <button
              type="button" onClick={() => handleFeedback("up")}
              aria-label="Helpful" aria-pressed={feedback === "up"}
              style={{ background: feedback === "up" ? "rgba(0,229,160,0.18)" : "rgba(255,255,255,0.05)", border: `1px solid ${feedback === "up" ? "rgba(0,229,160,0.4)" : "rgba(255,255,255,0.1)"}`, borderRadius: 6, padding: "3px 8px", fontSize: 12, cursor: "pointer", color: feedback === "up" ? "#00E5A0" : "#94A3B8" }}
            ><ThumbsUp size={14} aria-hidden="true" /></button>
            <button
              type="button" onClick={() => handleFeedback("down")}
              aria-label="Not helpful" aria-pressed={feedback === "down"}
              style={{ background: feedback === "down" ? "rgba(255,77,106,0.18)" : "rgba(255,255,255,0.05)", border: `1px solid ${feedback === "down" ? "rgba(255,77,106,0.4)" : "rgba(255,255,255,0.1)"}`, borderRadius: 6, padding: "3px 8px", fontSize: 12, cursor: "pointer", color: feedback === "down" ? "#FF8FA3" : "#94A3B8" }}
            ><ThumbsDown size={14} aria-hidden="true" /></button>
            {feedback && <span style={{ fontSize: 11, color: "#64748B", alignSelf: "center" }}>Thanks for feedback</span>}
          </div>
        )}

        {!isUser && !isError && (
          <button
            type="button"
            onClick={handleCopy}
            aria-label="Copy response"
            title="Copy response"
            style={{
              position: "absolute",
              top: 10,
              right: 10,
              background: copied
                ? "rgba(0,229,160,0.15)"
                : "rgba(255,255,255,0.05)",
              border: `1px solid ${copied ? "rgba(0,229,160,0.3)" : "rgba(255,255,255,0.1)"}`,
              borderRadius: 6,
              padding: "3px 8px",
              fontSize: 11,
              color: copied ? "#00E5A0" : "#64748B",
              cursor: "pointer",
              transition: "all 0.2s",
              fontFamily: "var(--font-body)",
            }}
          >
            {copied ? <><Check size={12} aria-hidden="true" /> Copied</> : <Copy size={12} aria-hidden="true" />}
          </button>
        )}
      </div>
    </motion.div>
  );
};
