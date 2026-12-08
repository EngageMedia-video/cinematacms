import { Icon } from '../../shared/components';
import { cn } from '../../shared/utils/classNames';
import { getImpactIconConfig } from '../../video-viewer/components/community-impact/impactIcons';

/** The category's icon in its colours, from the film page's Community Impact section. */
export function CategoryIcon({ category }) {
	const emblem = getImpactIconConfig(category);
	return (
		<span
			aria-hidden="true"
			data-testid="category-emblem"
			className={cn(
				'inline-flex size-8 shrink-0 items-center justify-center rounded-full',
				emblem.iconShellClassName
			)}
		>
			<Icon name={emblem.iconName} size={18} decorative />
		</span>
	);
}

/** The category's icon, then its label. */
export function CategoryEmblem({ category, label }) {
	return (
		<span className="inline-flex items-center gap-2 whitespace-nowrap">
			<CategoryIcon category={category} />
			<span className="body-body-12-medium text-text">{label}</span>
		</span>
	);
}
