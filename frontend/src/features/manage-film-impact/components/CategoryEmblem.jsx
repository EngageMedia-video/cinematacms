import { Icon } from '../../shared/components';

const EMBLEMS = {
	screening: { icon: 'filmReel', className: 'bg-bg-emblem-blue-deep text-text-on-emblem' },
	featured: { icon: 'eye', className: 'bg-bg-emblem-blue text-text-on-emblem' },
	saves: { icon: 'bookmark', className: 'bg-bg-emblem-green text-text-on-emblem-green' },
	academic: { icon: 'bookOpen', className: 'bg-bg-emblem-orange text-text-accent' },
	curated: { icon: 'checklist', className: 'bg-bg-emblem-gray text-text-on-emblem' },
};

/** The category's icon in its emblem colours, then its label. */
export function CategoryEmblem({ category, label }) {
	const emblem = EMBLEMS[category] ?? EMBLEMS.screening;
	return (
		<span className="inline-flex items-center gap-2 whitespace-nowrap">
			<span
				aria-hidden="true"
				className={`inline-flex size-8 shrink-0 items-center justify-center rounded-full ${emblem.className}`}
			>
				<Icon name={emblem.icon} size={16} decorative />
			</span>
			<span className="body-body-12-medium text-text">{label}</span>
		</span>
	);
}
