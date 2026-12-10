/* Run the shipped controls in a small DOM stub; no browser, network or UI access. */
class Element {
  constructor(value=''){this._value=String(value);this.options=[];this.listeners={};this.innerHTML='';this.textContent='';}
  get value(){return this._value;}
  set value(value){this._value=String(value);}
  append(option){this.options.push(option);if(this.options.length===1&&!this.value)this.value=option.value;}
  replaceChildren(...options){this.options=[];this.value='';options.forEach(o=>this.append(o));}
  addEventListener(name,fn){this.listeners[name]=fn;}
  change(value){this.value=value;this.listeners.change();}
}
const elements={};
for(const [id,value] of Object.entries({section:'',view:'profile',basis:'normalized',interval:'',compare:'none',focus:'all',shape:'box'})) elements[id]=new Element(value);
for(const id of ['interval-label','compare-label','shape-label','phase-label','status','chart','plot-data'])elements[id]=new Element();
elements['plot-data'].textContent=JSON.stringify(PAYLOAD);
const document={getElementById:id=>{if(!elements[id])throw Error('Unknown element '+id);return elements[id];},createElement:()=>new Element()};
function assert(condition,message){if(!condition)throw Error(message);}
function healthy(){assert(elements.chart.innerHTML.startsWith('<svg'),'SVG missing');assert(!/NaN|Infinity|undefined|null/.test(elements.chart.innerHTML),'Nonfinite chart coordinate');}
