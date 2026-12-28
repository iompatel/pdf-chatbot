import React from "react";

export interface CreditMember {
  name: string;
  github: string;
  role: string;
  url: string;
}

export const COPYRIGHT_YEAR = 2026;

export const SPECIAL_THANKS_MEMBERS: readonly CreditMember[] = [
  {
    name: "Om Patel",
    github: "@iompatel",
    role: "Maintainer & Production",
    url: "https://github.com/iompatel",
  },
  {
    name: "Jay Chavda",
    github: "@ijaychavda",
    role: "Original Creator",
    url: "https://github.com/ijaychavda",
  },
] as const;

export function CreditLinks({ showRole = false }: { showRole?: boolean }) {
  return (
    <span className="inline-flex flex-wrap items-center justify-center gap-x-2 gap-y-1">
      {SPECIAL_THANKS_MEMBERS.map((member, index) => (
        <React.Fragment key={member.github}>
          {index > 0 && <span aria-hidden="true" className="opacity-50">·</span>}
          <a
            href={member.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 font-medium text-[var(--text-secondary)] transition hover:text-[var(--text-primary)] hover:underline"
            title={`${member.name} (${member.role})`}
          >
            <span>{member.name}</span>
            <span className="text-[var(--text-tertiary)]">{member.github}</span>
            {showRole && (
              <span className="text-[11px] font-normal text-[var(--text-tertiary)]">
                ({member.role})
              </span>
            )}
          </a>
        </React.Fragment>
      ))}
    </span>
  );
}

export function CompactCreditsFooter({ className = "" }: { className?: string }) {
  return (
    <div
      className={`flex flex-col items-center gap-1.5 text-center text-[11.5px] leading-relaxed text-[var(--text-tertiary)] ${className}`}
    >
      <p>
        © {COPYRIGHT_YEAR} PDF Chatbot · MIT License
      </p>
      <p className="flex flex-wrap items-center justify-center gap-x-1.5 gap-y-0.5">
        <span>Special thanks:</span>
        <CreditLinks />
      </p>
    </div>
  );
}

export function SidebarCreditsFooter() {
  return (
    <div className="mt-2 border-t border-[var(--separator)] px-3 pt-2.5 text-[10.5px] leading-snug text-[var(--text-tertiary)]">
      <p>© {COPYRIGHT_YEAR} PDF Chatbot</p>
      <p className="mt-0.5 flex flex-wrap items-center gap-x-1">
        <span>Thanks:</span>
        {SPECIAL_THANKS_MEMBERS.map((member, index) => (
          <React.Fragment key={member.github}>
            {index > 0 && <span aria-hidden="true">·</span>}
            <a
              href={member.url}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium text-[var(--text-secondary)] transition hover:text-[var(--text-primary)] hover:underline"
              title={`${member.name} — ${member.role}`}
            >
              {member.github}
            </a>
          </React.Fragment>
        ))}
      </p>
    </div>
  );
}
