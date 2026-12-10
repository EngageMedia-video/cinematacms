import { useRef } from 'react';
import { cn } from '../../shared/utils/classNames';

/**
 * Status tabs over one shared results panel. Tabs: {value, label, count}.
 * Arrow keys, Home and End move between tabs, as in the WAI-ARIA tabs pattern.
 */
export function ManageStatusTabs({ label, tabs, value, onChange, panelId, idPrefix }) {
	const tabRefs = useRef([]);

	function select(index) {
		const tab = tabs[(index + tabs.length) % tabs.length];
		tabRefs.current[(index + tabs.length) % tabs.length]?.focus();
		onChange(tab.value);
	}

	function handleKeyDown(event, index) {
		const moves = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1 };
		if (!(event.key in moves)) return;
		event.preventDefault();
		select(moves[event.key]);
	}

	return (
		<div
			role="tablist"
			aria-label={label}
			className="flex gap-1 overflow-x-auto border-b border-border max-sm:flex-nowrap sm:flex-wrap"
		>
			{tabs.map((tab, index) => {
				const selected = tab.value === value;
				return (
					<button
						key={tab.value}
						ref={(element) => {
							tabRefs.current[index] = element;
						}}
						type="button"
						role="tab"
						id={`${idPrefix}-${tab.value}`}
						aria-selected={selected}
						aria-controls={panelId}
						tabIndex={selected ? 0 : -1}
						onClick={() => onChange(tab.value)}
						onKeyDown={(event) => handleKeyDown(event, index)}
						className={cn(
							'-mb-px inline-flex cursor-pointer items-center gap-2 whitespace-nowrap border-0 border-b-2 border-solid bg-transparent px-4 py-3 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring-focus',
							selected
								? 'body-body-14-bold border-text-accent text-text-strong'
								: 'body-body-14-medium border-transparent text-text-muted hover:text-text-strong'
						)}
					>
						{tab.label}
						<span className="body-body-12-bold min-w-[22px] rounded-full bg-bg-surface-muted px-1.5 text-center leading-5 text-text">
							{tab.count ?? '–'}
						</span>
					</button>
				);
			})}
		</div>
	);
}
