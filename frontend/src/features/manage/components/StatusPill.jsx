import { cn } from '../../shared/utils/classNames';

const TONE_CLASSES = {
	warning: 'bg-bg-warning-subtle text-text-warning',
	success: 'bg-bg-success-subtle text-text-success',
	danger: 'bg-bg-danger-subtle text-text-danger',
	neutral: 'bg-bg-surface-muted text-text',
};

export function StatusPill({ tone = 'neutral', children }) {
	return (
		<span
			className={cn(
				'body-body-12-medium inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5',
				TONE_CLASSES[tone] ?? TONE_CLASSES.neutral
			)}
		>
			<span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
			{children}
		</span>
	);
}
