import { useId } from 'react';
import { money, roundMoney } from '../api';
import type { Estimate } from '../api';

type Props = { estimate: Estimate; autonomous: boolean };

// The likely cost of the next job as a range, and the cap when there is one
export function estimateText(estimate: Estimate) {
    const low = money(estimate.dollars);
    const high = money(estimate.high);

    return `Est: ~${low}${high === low ? '' : ` – ${high}`}`;
}

// Where the figure comes from, kept out of the way until someone asks
export function estimateReason(estimate: Estimate, autonomous: boolean) {
    const guess = estimate.price_is_a_guess ? ' No price is known for this model, so a high one is assumed.' : '';

    if (estimate.runs === 0) {
        return {
            title: `Baseline estimate (${autonomous ? 'medium' : 'small'} task)`,
            body: `Based on initial model defaults. Accuracy improves as you run jobs.${guess}`,
        };
    }

    return { title: 'Based on real work', body: `From ${estimate.basis}.${guess}` };
}

export default function EstimatePill({ estimate, autonomous }: Props) {
    const id = useId();
    const reason = estimateReason(estimate, autonomous);

    return (
        <span className="estimatePill" data-testid="estimate" tabIndex={0} aria-describedby={id}>
            {estimateText(estimate)}
            {estimate.cap !== null && <span className="estimateCap"> · Cap: {roundMoney(estimate.cap)}</span>}
            <span className="estimateTip" role="tooltip" id={id}>
                <strong>{reason.title}</strong>
                {reason.body}
            </span>
        </span>
    );
}
