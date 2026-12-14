// Template literals are trusted markup. Every interpolated value is text unless
// composed here as another template or a locally authored SVG.
type Binding = { name: string; type: string; handle: EventListener };
export class Markup {
  readonly value: string;
  readonly events: Binding[];
  constructor(value = '', events: Binding[] = []) {
    this.value = value;
    this.events = events;
  }
}
export type Content = string | number | boolean | null | undefined | Markup | readonly Content[];

const entities: Record<string,string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export function html(parts: TemplateStringsArray, ...values: Content[]): Markup {
  const events: Binding[] = [];
  function serialize(item: Content): string {
    if (item instanceof Markup) {
      events.push(...item.events);
      return item.value;
    }
    if (item == null || item === false) return '';
    if (Array.isArray(item)) return item.map(serialize).join('');
    return String(item).replace(/[&<>"']/g, char => entities[char]);
  }
  return new Markup(values.reduce<string>((s, item, i) => s + serialize(item) + parts[i + 1], parts[0]), events);
}

let sequence = 0;
export function on<K extends keyof HTMLElementEventMap>(type: K, fn: (event: HTMLElementEventMap[K]) => void): Markup {
  const name = 'data-ev-' + ++sequence;
  return new Markup(name, [{ name, type, handle: fn as EventListener }]);
}

export function render(el: Element, content: Markup) {
  el.innerHTML = content.value;
  if (!content.events.length) return;
  const bindings = new Map(content.events.map(event => [event.name, event]));
  for (const node of el.querySelectorAll('*')) {
    for (const key of node.getAttributeNames()) {
      const binding = bindings.get(key);
      if (!binding) continue;
      node.removeAttribute(key);
      node.addEventListener(binding.type, binding.handle);
    }
  }
}

export function find<T extends HTMLElement = HTMLElement>(root: ParentNode, selector: string): T {
  const el = root.querySelector<T>(selector);
  if (!el) throw new Error('页面组件缺失 ' + selector);
  return el;
}
