'use client';

import { useEffect, useRef, useState } from 'react';
import { fetchTicketRecipe } from '../lib/api';

function IngredientList({ title, text }) {
  const entries = (text || '').split('\n').map((line) => line.trim()).filter(Boolean);
  if (!entries.length) return null;
  return <div className="ticket-ingredient-block"><h4>{title}</h4><ul className="ticket-ingredients">
    {entries.map((row, n) => {
      const [name, ...amount] = row.split('|').map((word) => word.trim());
      return <li key={n}><span>{name}</span>{amount.join(' | ') && <strong>{amount.join(' | ')}</strong>}</li>;
    })}
  </ul></div>;
}

export default function TicketRecipeDrawer({ line, onClose, operator=null }) {
  const dialog = useRef(null);
  const outsideDown = useRef(false);
  const [recipe, setRecipe] = useState(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const recipeTitle = line.item_name_snapshot;
  const serviceLines = (recipe?.service_steps || '').split('\n').map((step) => step.trim()).filter(Boolean);

  useEffect(() => {
    const node = dialog.current;
    if (!node.open) node.showModal();
    return () => { if (node.open) node.close(); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    fetchTicketRecipe(line.line_id, controller.signal,operator).then((value) => {
      if (!controller.signal.aborted) setRecipe(value);
    }).catch(() => {
      if (!controller.signal.aborted) setError('Could not load the recipe. The ticket is unchanged.');
    });
    return () => controller.abort();
  }, [line.line_id, retry, operator]);
  return (
    <dialog ref={dialog} className="ticket-recipe-drawer" aria-labelledby="ticket-recipe-title"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onPointerDown={(event) => { outsideDown.current = event.target === event.currentTarget; }}
      onClick={(event) => { if (outsideDown.current && event.target === event.currentTarget) onClose(); }}>
      <div className="ticket-recipe-surface">
        <header className="ticket-recipe-heading">
          <div><p className="small muted">{line.order_no || 'Kitchen ticket'}{line.table_label ? ` · ${line.table_label}` : ''} · {Number(line.quantity || 1)}×</p><h2 id="ticket-recipe-title">{recipeTitle}</h2></div>
          <button type="button" className="secondary" onClick={onClose} aria-label="Close recipe">Close</button>
        </header>
        <section aria-label="Service recipe">
          {line.note && <p className="ticket-recipe-note"><strong>Ticket note:</strong> {line.note}</p>}
          <h3 className="ticket-recipe-section-label">Service recipe</h3>
          {!recipe && !error && <p role="status">Loading recipe…</p>}
          <IngredientList title="Ingredients per order" text={recipe?.service_ingredients} />
          {recipe?.service_ingredients && serviceLines.length > 0 && <h4 className="ticket-steps-label">To serve</h4>}
          {serviceLines.length === 1 && <p className="ticket-recipe-steps">{serviceLines[0]}</p>}
          {serviceLines.length > 1 && <ol className="ticket-recipe-list">{serviceLines.map((step, index) => <li key={index}>{step.replace(/^\d+\s*[.)]\s*/, '')}</li>)}</ol>}
          {recipe?.availability === 'unavailable' && <p role="alert">Inventory recipes are temporarily unavailable. The ticket is unchanged.</p>}
          {recipe && recipe.availability !== 'unavailable' && !recipe.service_steps && <p className="muted">No Inventory recipe is linked to this item yet. Check with your kitchen lead.</p>}
          {!!error && <p role="alert" className="error-text">{error}</p>}
          {((!recipe && !!error) || recipe?.availability === 'unavailable') && <button type="button" onClick={() => { setRecipe(null); setError(''); setRetry((count) => count + 1); }}>Try again</button>}
        </section>
        {(recipe?.prep_steps || recipe?.prep_ingredients) && <details className="ticket-recipe-prep"><summary>Preparation recipe</summary>
          <div className="ticket-prep-content">
            {recipe.prep_yield && <p className="ticket-recipe-yield"><strong>Batch yield:</strong> {recipe.prep_yield}</p>}
            <IngredientList title="Batch ingredients" text={recipe.prep_ingredients} />
            {recipe.prep_steps && <><h4 className="ticket-steps-label">Full prep method</h4><p className="ticket-recipe-steps">{recipe.prep_steps}</p></>}
          </div>
        </details>}
        <p className="ticket-recipe-dismiss small muted">Tap outside to return to the ticket.</p>
      </div>
    </dialog>
  );
}
