import { mount } from 'svelte';
import './styles/app.css';
import App from './App.svelte';
import { live } from './lib/live.svelte';

live.start();
mount(App, { target: document.getElementById('app')! });
